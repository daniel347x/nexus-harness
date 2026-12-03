/* U28 P4 · ownership and reachability at the actual desktop shell.
 *
 * Every test here drives the real static/sessions.js through u23-desktop-fixture.cjs (node:vm)
 * and the real shared conversation modules (reader, row, model, selection, rounds, presenter).
 * The fixture supplies VM DOM mechanics and inert protocol replies only; it never replaces a
 * product handler, the selection owner or a model algorithm. A route is judged by what the real
 * shell does: which intent it takes, which reads it issues, whether the shown model survives.
 *
 * Plan: [ap:VGXNT2] rev 1 F3 §3, §5 P4 (T2, T3, T6). Base: 2ce2a885 (tree a3013e73).
 * The Reconnect row is red at the base: reconnect still ends in browse(...,{reload:true}) and
 * therefore in presentView -> reset. Every other row is preserved behaviour.
 */
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const H = require('./conversation-harness.cjs');
const D = require('./u23-desktop-fixture.cjs');
const {fixture, capture, held, copy, retained, retainedSpan, currentOrder,
  fresh, gap, pendingRenewal} = D;

function loadedWords(f) {
  return Array.from(f.model.snapshot().order, key => f.model.lookupRow(key).event.text);
}
function sameMountedView(f, before) {
  assert.equal(f.model.snapshot().viewId, before.viewId, 'The shown conversation stays the same view');
  assert.deepEqual(structuredClone(f.model.snapshot().binding), before.binding, 'The binding stays the shown one');
  assert.deepEqual(structuredClone(f.model.snapshot().coverage), before.coverage, 'The resident coverage is unchanged');
  assert.equal(f.el('history-viewport').scrollTop, before.scroll, 'The reading place is unchanged');
  for (const row of before.rows)
    assert.equal(f.api.state.rows.get(row.key)?.node, row.node, 'The mounted row stays attached');
}
function noTargetSince(f, at) {
  assert.deepEqual(f.messages.slice(at).filter(message =>
    /target|use-target/.test(message.type || '') || message.type === 'hello'), [],
  'A read-only or superseded adapter emits no target handshake');
}
function turnFor(f, row, seq = 11, extra = {}) {
  const sample = [...f.wire.datasets.values()].find(candidate =>
    candidate.descriptor.sessionRef === row.sessionRef);
  const event = sample?.events.find(item => item.seq === seq);
  return {session:{kind:'viewer', title:row.title, descriptor:{
    backend:row.backend === 'history' ? 'history' : row.backend === 'opencode' ? 'opencode' : 'claude',
    identity:f.api.identityOf(row), key:row.key || row.archived?.key,
    id:row.id, source:row.source, uuid:row.uuid, parentUuid:row.parentUuid,
    agentId:row.agentId, executionId:row.executionId,
    scopeLabel:row.scopes?.[0]?.label || 'main',
  }}, seq, uuid:event?.uuid || null, readOnly:true, ...extra};
}
// The next request of any lane, or of the read lane only, is held inside the real fixture actor.
function holdNext(f, id, extra = {}) { f.wire.plan({id, hold:true, ignoreAbort:true, ...extra}); }
function holdNextRead(f, id, extra = {}) { holdNext(f, id, {lane:'read', ...extra}); }
function conversationRead(f, record) {
  return record.path === '/api/conversation/binding' ||
    /^\/api\/(?:claude|opencode|history)\/events$/.test(record.path);
}
function flashed(f) {
  return [...f.api.state.rows].filter(([, row]) => row.node.classList.contains('reveal-flash')).map(([key]) => key);
}
function programsControl(f, row) {
  const token = row.executionId || row.uuid || row.id;
  const open = f.doc.querySelectorAll('.session-open').find(node =>
    String(node.dataset.anchor).includes(token));
  const control = open?.closest('.session-item')?.querySelector('.session-conversation');
  assert.equal(typeof control?.onclick, 'function',
    'The actual rendered Programs/History conversation control exists for ' + token);
  return control;
}
async function openCodePeer(f, name = 'u28-p4-oc-peer') {
  const peer = H.makeScaleFixture({source:'opencode', rows:220, seed:name});
  const id = 'ses_u28peer0000000001';
  Object.assign(peer.descriptor, {id, sessionRef:id, title:'Fixture OpenCode peer'});
  peer.sessionKey = 'opencode:' + id;
  peer.viewId = 'opencode:' + id;
  for (const event of peer.events) {
    event.uuid = 'msg_u28peer_' + event.seq;
    if (event.star) event.star.key = 'item:' + peer.sessionKey + '@' + event.uuid;
    for (const call of event.calls || []) if (call.star)
      call.star.key = 'item:' + peer.sessionKey + '@' + event.uuid + '/' + call.id;
  }
  f.wire.datasets.set(name, peer);
  // A second same-projection session needs its own C13 data actor. Generate the
  // explicit first page there; the primary actor's held reply uses those exact
  // bytes rather than looking the peer up again by the shared source label.
  const wire = H.makeReader({fixtures:[peer], origin:f.origin});
  const response = await wire.actor('desktop', 'u28-oc-peer').fetch('/api/opencode/events?id=' + id);
  return {sample:peer, page:await response.json()};
}

test('U28 P4 sidebar row reaches the shared owner', async t => {
  const f = await fixture(t, {references:true});
  // A desktop row press is a deliberate open (deliberateOpen clears the view-only mark).
  f.api.state.viewOnly = null;
  const before = capture(f);
  await f.api.list();
  await f.pump(20);
  const row = f.api.state.inventory.find(candidate =>
    candidate.executionId === f.sample.descriptor.executionId);
  assert.ok(row, 'The listed inventory holds the shown Manager row');
  const address = f.api.u23Fixture.claudeOpen(row, f.api.state.session.title);
  assert.deepEqual({sessionRef:address.sessionRef, scopeRef:address.scopeRef,
    executionId:address.executionId, uuid:address.uuid},
  {sessionRef:f.sample.descriptor.sessionRef, scopeRef:f.sample.descriptor.scopes[0].scopeRef,
    executionId:f.sample.descriptor.executionId, uuid:f.sample.descriptor.uuid},
  'The row addresses the shown conversation exactly');

  // Drive the rendered control, not a substitute direct browse call: a regression
  // in row wiring must be observable even while the public browse export survives.
  const control = programsControl(f, row);
  const start = f.requests.length;
  control.onclick({stopPropagation(){}});
  await f.pump(20);
  assert.equal(f.api.u23Fixture.selection().snapshot().intent.kind, 'manager',
    'The desktop row press allocates the Manager choice intent before it opens');
  assert.equal(f.requests.length, start, 'A same-view row press reads nothing');
  assert.equal(f.counts.open, before.counts.open, 'A same-view row press opens no model');
  assert.equal(f.counts.close, before.counts.close, 'A same-view row press closes no model');
  sameMountedView(f, before);

  // A cold exact acquisition for the peer row, held at its binding; then a newer press on the
  // shown row; the late acquisition may not publish over it.
  f.api.state.inventory = [];
  holdNext(f, 'sidebar-cold-binding', {path:'/api/conversation/binding'});
  const cold = f.api.showTurn(turnFor(f, f.peer.descriptor));
  await f.observe(() => held(f, 'sidebar-cold-binding'), 'the cold peer acquisition reached its binding read');
  f.advance(5);
  control.onclick({stopPropagation(){}});
  await f.pump(20);
  const chosen = capture(f);
  const words = loadedWords(f);
  f.wire.release('sidebar-cold-binding');
  await cold;
  await f.pump(20);
  assert.equal(f.api.state.session.executionId, f.sample.descriptor.executionId,
    'The sidebar row press keeps the conversation it chose');
  sameMountedView(f, chosen);
  assert.deepEqual(loadedWords(f), words);
});

test('U28 P4 live OpenCode reaches the shared owner', async t => {
  const f = await fixture(t, {source:'opencode', references:true});
  // A desktop row press is a deliberate open (deliberateOpen clears the view-only mark).
  f.api.state.viewOnly = null;
  const before = capture(f);
  const id = f.sample.descriptor.sessionRef;
  assert.match(id, /^ses_[A-Za-z0-9]{8,64}$/);

  // Same-view reselect by the full sid attaches without an acquisition read.
  const start = f.requests.length;
  const out = await f.api.openOpenCode(id);
  assert.equal(out.same, true, 'The live OpenCode reselect attaches the shown view');
  assert.equal(f.api.u23Fixture.selection().snapshot().intent.kind, 'manager',
    'A live OpenCode sid open allocates its own intent before it opens');
  assert.deepEqual(f.requests.slice(start).filter(record => conversationRead(f, record)), [],
    'A same-view OpenCode reselect reads no conversation');
  assert.equal(f.counts.open, before.counts.open);
  assert.equal(f.counts.close, before.counts.close);
  sameMountedView(f, before);

  // A cold live OpenCode open reaches the OpenCode reader exactly, under a held page, and a
  // later OpenCode choice wins; no Claude identity is discovered by either.
  const {sample:peer, page} = await openCodePeer(f), peerId = peer.descriptor.sessionRef;
  holdNextRead(f, 'opencode-cold-page', {path:'/api/opencode/events',
    match:request => request.query.id === peerId, reply:page});
  const late = f.api.openOpenCode(peerId);
  await f.observe(() => held(f, 'opencode-cold-page'), 'the cold OpenCode open reached its held page');
  const coldStart = f.requests.length;
  const chosen = await f.api.openOpenCode(id);
  assert.ok(chosen, 'The later OpenCode choice opened');
  const kept = capture(f);
  const opened = f.requests.slice(coldStart);
  assert.equal(opened.some(record => record.path === '/api/claude/events' ||
    record.path === '/api/claude/sessions' || record.path === '/api/claude/subagents'), false,
  'A live OpenCode open uses no Claude reader and no Claude inventory');
  assert.ok(opened.every(record => record.path !== '/api/conversation/binding' ||
    record.query.projection === 'opencode'),
  'An OpenCode descriptor refresh stays inside the OpenCode projection');
  f.wire.release('opencode-cold-page');
  await late;
  await f.pump(20);
  assert.equal(f.api.state.session.id, id, 'The later OpenCode choice keeps its conversation');
  sameMountedView(f, kept);
  const coldRead = f.requests.find(record => record.path === '/api/opencode/events' &&
    record.query.id === peerId);
  assert.ok(coldRead, 'The superseded OpenCode open used the exact OpenCode reader');
  assert.ok(f.requests.some(record => record.path === '/api/opencode/events' &&
    record.query.id === id), 'The shown OpenCode conversation read its own sid');
});

test('U28 P4 History row reaches the shared owner', async t => {
  const f = await fixture(t, {source:'history', references:true});
  const before = capture(f);
  f.api.state.archive = {claude:[copy(f.sample.descriptor)], opencode:[], units:[]};
  f.api.state.inventory = [copy(f.sample.descriptor)];
  f.api.inventory();
  f.api.state.sections.collapsed.clear(); // After fresh-arrival seeding, open the History section.
  f.api.inventory(true);
  const session = f.api.u23Fixture.historySession(copy(f.sample.descriptor));
  assert.equal(session.backend, 'history');
  assert.equal(session.storeRef, 'history');
  assert.equal(session.targetRef, null, 'The archived copy is never a Send target');
  const message = f.api.u23Fixture.historyOpen(session);
  assert.ok(message, 'The actual History row message is produced');
  assert.equal(message.backend, 'history');
  assert.equal(message.key, f.sample.sessionKey);

  const start = f.requests.length;
  programsControl(f, session).onclick({stopPropagation(){}});
  await f.pump(20);
  assert.ok(f.api.u23Fixture.selection().snapshot().intent,
    'The History row allocates its own selection intent before it opens');
  assert.equal(f.requests.length, start, 'A same-view History reselect reads nothing');
  assert.equal(f.counts.open, before.counts.open);
  assert.equal(f.counts.close, before.counts.close);
  sameMountedView(f, before);
  const run = f.model.snapshot();
  assert.equal(run.binding.projection, 'history');
  assert.equal(run.binding.sessionKey, f.sample.sessionKey);
  assert.equal(f.api.state.target, null, 'The archived copy never becomes the editor target');
  assert.equal(f.el('history-target').disabled, true);

  // Its first open used History pages only.
  assert.equal(f.requests.some(record => record.path === '/api/claude/events' ||
    (record.path === '/api/opencode/events' && record.status === 200)), false,
  'History reads no live copy');
});

test('U28 P4 archived child lookup carries its original intent', async t => {
  const childUuid = 'a'.repeat(8) + '-aaaa-4aaa-8aaa-' + 'a'.repeat(12);
  const childKey = 'claude:cc-' + childUuid;
  const childData = H.makeScaleFixture({source:'history', rows:12, seed:'u28-p4-archived-child'});
  Object.assign(childData.descriptor, {uuid:childUuid, sessionRef:'u28_p4_child_session',
    scopeRef:'u28_p4_child_scope', title:'Archived child conversation',
    scopes:[{label:'main', scopeRef:'u28_p4_child_scope'}],
    archived:{key:childKey, archivedAt:1792001000, prunedAt:null}, key:childKey});
  childData.sessionKey = childKey;
  childData.viewId = 'history:' + childKey;
  for (const event of childData.events) {
    if (event.star) event.star.key = 'item:' + childKey + '@' + event.uuid;
    for (const call of event.calls || []) if (call.star)
      call.star.key = 'item:' + childKey + '@' + event.uuid + '/' + call.id;
  }
  const childWire = H.makeReader({fixtures:[childData]});
  const childResponse = await childWire.actor('desktop', 'u28-archived-child')
    .fetch('/api/history/events?key=' + encodeURIComponent(childKey));
  const childPage = await childResponse.json();
  const foundReply = {schemaVersion:1, backend:'history', claude:[copy(childData.descriptor)],
    opencode:[], missing:[]};
  let callSeq = null;
  const archivedFixture = async child => {
    const f = await fixture(child, {source:'history', references:true, prepare:sample => {
      const holder = [...sample.events].reverse().find(event => event.calls?.length);
      callSeq = holder.seq;
      Object.assign(holder.calls[0], {childKey});
    }});
    f.wire.datasets.set('u28-p4-archived-child', copy(childData));
    f.wire.plan({path:'/api/history/events', match:request => request.query.key === childKey,
      reply:childPage});
    return f;
  };
  const childLinkOf = f => {
    const row = [...f.api.state.rows.values()].find(candidate =>
      candidate.seq === callSeq && candidate.calls?.some(call => call.child));
    assert.ok(row, 'The archived call row is mounted with its real child link');
    return row.calls.find(call => call.child).child;
  };

  await t.test('a superseded lookup publishes nothing', async child => {
    const f = await archivedFixture(child);
    const link = childLinkOf(f);
    f.wire.plan({id:'u28-archived-child', path:'/api/history/sessions',
      match:request => request.query.keys === childKey, hold:true, ignoreAbort:true,
      reply:foundReply});
    link.onclick({stopPropagation(){}});
    await f.observe(() => held(f, 'u28-archived-child'), 'the child link reached its held archive lookup');
    assert.equal(f.api.u23Fixture.selection().snapshot().intent.kind, 'view',
      'The rendered child link takes its own intent before its lookup');
    f.advance(5);
    await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
    const chosen = capture(f), notice = f.el('sessions-notice').textContent;
    f.wire.release('u28-archived-child');
    await f.pump(40);
    assert.equal(f.api.state.session.sessionRef, f.peer.descriptor.sessionRef,
      'The newer choice keeps its conversation');
    sameMountedView(f, chosen);
    assert.equal(f.el('sessions-notice').textContent, notice,
      'A superseded archive lookup publishes no notice');
    assert.equal(f.requests.some(record => record.path === '/api/history/events' &&
      record.query.key === childKey), false, 'The superseded lookup never opens the child');
  });

  await t.test('the current child control opens its archived child', async child => {
    const f = await archivedFixture(child);
    const link = childLinkOf(f);
    f.wire.plan({id:'u28-archived-current', path:'/api/history/sessions',
      match:request => request.query.keys === childKey, hold:true, ignoreAbort:true,
      reply:foundReply});
    const messages = f.messages.length;
    link.onclick({stopPropagation(){}});
    await f.observe(() => held(f, 'u28-archived-current'), 'the current child press reached its held archive lookup');
    f.wire.release('u28-archived-current');
    await f.observe(() => f.api.state.session?.key === childKey, 'the current child press opens the archived child');
    await f.pump(20);
    assert.equal(f.api.state.session.backend, 'history');
    assert.equal(f.api.state.session.archivedBackend, 'claude');
    assert.equal(f.api.state.target, null, 'The archived child is never a Send target');
    noTargetSince(f, messages);
    assert.ok(f.requests.some(record => record.path === '/api/history/events' &&
      record.query.key === childKey), 'The child opened through its History pages');
    assert.equal(f.requests.some(record => record.path === '/api/claude/events' ||
      record.path === '/api/opencode/events'), false, 'The archived child opens no live copy');
  });
});

test('U28 P4 Programs reselect attaches without reads or reset', async t => {
  const f = await fixture(t, {references:true});
  await f.api.list();
  await f.pump(20);
  const before = capture(f);
  const key = f.model.snapshot().order[Math.floor(f.model.snapshot().order.length / 2)];
  const node = f.api.state.rows.get(key).node;
  f.doc.activeElement = node;
  f.el('history-viewport').scrollTop = 640;
  f.model.setFollow(false, {byScroll:true});
  await f.pump(5);
  const place = capture(f);

  const start = f.requests.length;
  programsControl(f, f.sample.descriptor).onclick({stopPropagation(){}});
  await f.pump(20);
  assert.equal(f.api.u23Fixture.selection().snapshot().intent.kind, 'manager',
    'The Programs row choice allocates its Manager intent before it attaches');
  assert.equal(f.requests.length, start, 'Reselecting the shown Programs row reads nothing');
  assert.equal(f.counts.open, before.counts.open, 'Reselect attaches the already-open model');
  assert.equal(f.counts.close, before.counts.close, 'Reselect never resets the shown conversation');
  sameMountedView(f, place);
  assert.equal(f.api.state.rows.get(key).node, node, 'The mounted row keeps its node');
  assert.equal(f.doc.activeElement, node, 'Reselect steals no focus');
  assert.deepEqual([...f.model.snapshot().order], before.rows.map(row => row.key));
});

test('U28 P4 starred Show reaches the exact shared owner', async t => {
  const f = await fixture(t, {itemStars:true, references:true});
  const source = f.model.snapshot().order.map(key => f.model.lookupRow(key))
    .find(row => row.event.star?.key && row.event.kind === 'assistant');
  assert.ok(source, 'A resident assistant row carries its exact star');
  const start = f.requests.length, messages = f.messages.length;
  assert.equal(await f.api.showStar(source.event.star.key, {label:{program:'ABC123'}}), true);
  assert.equal(f.api.u23Fixture.selection().snapshot().intent.kind, 'show',
    'A ★ Show allocates its Show intent before it lands');
  assert.equal(f.requests.length, start, 'A resident ★ Show reads nothing');
  noTargetSince(f, messages);
  assert.deepEqual(flashed(f), [source.key], 'Only the addressed resident row flashes');

  // A cold exact-key item while the inventory is unavailable uses item resolution and exact binding.
  const peerEvent = f.peer.events.find(event => event.star?.key && event.kind === 'assistant');
  f.api.state.inventory = [];
  f.inventory('unavailable');
  const coldStart = f.requests.length;
  assert.equal(await f.api.showStar(peerEvent.star.key, {label:{program:'SAVE01', title:'Saved item'}}), true);
  assert.equal(f.api.state.session.uuid, f.peer.descriptor.uuid, 'The cold star opens its own conversation');
  const reads = f.requests.slice(coldStart);
  assert.ok(reads.some(record => record.path === '/api/conversation/binding' &&
    record.query.sessionKey === f.peer.sessionKey), 'The cold star resolves the exact binding');
  assert.equal(reads.some(record => ['/api/claude/sessions', '/api/claude/subagents',
    '/api/opencode/programs', '/api/history/programs'].includes(record.path)), false,
  'A cold star never walks an inventory for the shown identity');
  assert.equal(flashed(f).length, 1, 'The cold star flashes one exact row');
  const cold = capture(f);

  // A late exact star reply cannot republish over the newer cold Show.
  holdNext(f, 'star-late-binding', {path:'/api/conversation/binding'});
  const late = f.api.showStar(source.event.star.key, {label:{program:'ABC123'}});
  await f.observe(() => held(f, 'star-late-binding'), 'the superseded star reached its binding read');
  f.advance(5);
  await f.api.browse(f.api.state.session, f.api.state.scope);
  const chosen = capture(f);
  f.wire.release('star-late-binding');
  await late;
  await f.pump(20);
  assert.equal(f.api.state.session.uuid, f.peer.descriptor.uuid, 'The later cold Show keeps its conversation');
  sameMountedView(f, chosen);
  assert.ok(cold.rows.length);
});

test('U28 P4 View turn reaches the exact shared owner', async t => {
  const f = await fixture(t, {references:true});
  const before = capture(f);
  const index = Math.floor(f.model.snapshot().order.length / 2);
  const key = f.model.snapshot().order[index];
  const node = f.api.state.rows.get(key).node;
  const turn = copy(f.api.turnAt(node));
  assert.ok(turn, 'The real turnAt producer captured the mounted turn');
  assert.equal(turn.seq, f.model.lookupRow(key).seq);
  assert.equal(turn.uuid, f.model.lookupRow(key).event.uuid);

  // A resident turn is a model ensureRow on the shown model: no read, exact centre and flash.
  const start = f.requests.length;
  assert.equal(await f.api.showTurn(turn), true);
  assert.equal(f.api.u23Fixture.selection().snapshot().intent.kind, 'show',
    'A View turn allocates its Show intent before it centres');
  assert.equal(f.requests.length, start, 'A resident View turn reads nothing');
  assert.equal(f.counts.open, before.counts.open);
  assert.equal(f.counts.close, before.counts.close);
  assert.deepEqual(flashed(f), [key], 'Only the addressed turn flashes');
  assert.equal(f.model.snapshot().viewId, before.viewId);

  // A cold View turn acquires its exact binding first, then the model lands it.
  const peerTurn = turnFor(f, f.peer.descriptor);
  const coldStart = f.requests.length;
  assert.equal(await f.api.showTurn(peerTurn), true);
  assert.equal(f.api.state.session.uuid, f.peer.descriptor.uuid, 'The cold View turn opens its own conversation');
  const reads = f.requests.slice(coldStart);
  assert.ok(reads.some(record => record.path === '/api/conversation/binding' &&
    record.query.sessionKey === f.peer.sessionKey), 'The cold View turn uses the exact binding route');
  assert.equal(reads.some(record => record.path === '/api/claude/sessions'), false,
    'A cold View turn never discovers identity from an inventory');
  const cold = capture(f);
  assert.deepEqual(flashed(f), [f.model.lookupRow(peerTurn.uuid).key], 'The cold View turn flashes its own row');

  // An older press stamp cannot take the current jump.
  const start2 = f.requests.length;
  assert.equal(await f.api.showTurn({...turn, pressedAt:f.now() - 10}), false);
  assert.equal(f.requests.length, start2, 'An older press stamp begins no acquisition');
  sameMountedView(f, cold);
});

test('U28 P4 First uses the current model without reopening', async t => {
  const f = await fixture(t);
  const before = capture(f);
  assert.equal(f.model.snapshot().coverage.lo, 0);
  const start = f.requests.length;
  const landed = await f.api.toFirst();
  await f.pump(5);
  assert.equal(landed.outcome, 'landed', 'The resident First lands');
  assert.equal(f.requests.length, start, 'The resident First reads nothing');
  assert.equal(f.counts.open, before.counts.open, 'First on a resident start opens no model');
  assert.equal(f.counts.close, before.counts.close, 'First on a resident start closes no model');
  assert.equal(f.model.snapshot().modelId, before.modelId);
  assert.equal(f.model.snapshot().coverage.lo, 0);

  // Absent First extends the same contiguous run with the model's own earlier reads.
  const g = await fixture(t, {full:false});
  const absent = capture(g);
  assert.equal(g.model.snapshot().coverage.lo > 0, true, 'The narrowed control starts away from the first record');
  const reads = g.requests.length;
  const out = await g.api.toFirst();
  await g.pump(5);
  assert.equal(out.outcome, 'landed', 'The absent First lands');
  const run = g.model.snapshot();
  assert.equal(run.coverage.lo, 0, 'First reaches the first record');
  assert.equal(g.counts.open, absent.counts.open, 'First extends the open model rather than reopening it');
  assert.equal(g.counts.close, absent.counts.close);
  currentOrder(g);
  const pages = g.requests.slice(reads);
  assert.ok(pages.every(record => !conversationRead(g, record) ||
    record.query.fromSeq !== undefined || record.query.cursor !== undefined),
  'First reads earlier pages by position, never a newest-page substitute');
  assert.equal(pages.some(record => record.path === '/api/claude/sessions'), false,
    'First walks no inventory');
});

test('U28 P4 Latest extends the current model without reopening', async t => {
  const f = await fixture(t);
  f.model.setFollow(false, {byScroll:true});
  await f.pump(5);
  const before = capture(f);
  const start = f.requests.length;
  const landed = await f.api.latest();
  await f.pump(5);
  assert.equal(landed.outcome, 'landed', 'Latest on a resident end lands');
  assert.equal(f.requests.length, start, 'Latest at the resident end reads nothing');
  assert.equal(f.model.snapshot().modelId, before.modelId);
  assert.equal(f.counts.open, before.counts.open);
  assert.equal(f.counts.close, before.counts.close);

  // An unloaded later range is drained by the model's own forward pages.
  const g = await fixture(t, {source:'host-replay', full:false});
  const absent = capture(g);
  assert.equal(g.model.snapshot().coverage.hi < g.data.events.length - 1, true,
    'The narrowed control starts before the newest record');
  const reads = g.requests.length;
  const out = await g.api.latest();
  await g.pump(10);
  assert.equal(out.outcome, 'landed', 'The absent Latest lands');
  assert.equal(g.model.snapshot().coverage.hi, g.data.events.length - 1, 'Latest reaches the newest record');
  assert.equal(g.counts.open, absent.counts.open, 'Latest extends the open model rather than reopening it');
  assert.equal(g.counts.close, absent.counts.close);
  currentOrder(g);
  const pages = g.requests.slice(reads);
  assert.ok(pages.every(record => !conversationRead(g, record) ||
    record.query.fromSeq !== undefined || record.query.cursor !== undefined),
  'Latest reads forward pages by position, never a list or a fresh window');
  assert.equal(pages.some(record => record.path === '/api/claude/sessions'), false,
    'Latest walks no inventory');

  // A pending renewal is awaited in place; the loaded rows survive it.
  const h = await fixture(t);
  const kept = capture(h);
  fresh(h);
  await gap(h, () => h.wire.plan({id:'latest-renewal', path:'/api/conversation/binding',
    hold:true, ignoreAbort:true}));
  await h.pump(20);
  await h.observe(() => held(h, 'latest-renewal'), 'the renewal of the Latest control is pending');
  pendingRenewal(h);
  const pendingAt = capture(h);
  const awaiting = h.api.latest();
  h.wire.release('latest-renewal');
  await awaiting;
  await h.pump(20);
  assert.equal(h.counts.close, kept.counts.close, 'Latest awaiting a renewal closes no model');
  assert.equal(h.counts.open, kept.counts.open, 'Latest awaiting a renewal opens no model');
  retained(h, pendingAt);
  assert.equal(h.model.snapshot().follow.on, true, 'Latest keeps Following after the renewal');
});

test('U28 P4 Reconnect uses in-place renewal rather than presentation', async t => {
  for (const source of D.SOURCES) await t.test(source, async child => {
    const f = await fixture(child, {source, references:true});
    const before = capture(f);
    assert.equal(before.rows.length, 1290, 'The full resident range is established before Reconnect');
    fresh(f);
    const match = record => record.path === '/api/conversation/binding' ||
      /^\/api\/(?:claude|opencode|history)\/events$/.test(record.path);
    f.wire.plan({id:'reconnect-first-read', match, hold:true, ignoreAbort:true});
    const reconnecting = f.api.reconnect();
    await f.observe(() => held(f, 'reconnect-first-read'), 'Reconnect reached its first conversation read');
    assert.equal(f.api.u23Fixture.selection().snapshot().intent.kind, 'reconnect',
      'Reconnect allocates its selection intent before any await');
    const pending = capture(f);
    // Pending phase: the loaded rows, their nodes, the place and the paused choice stay.
    assert.equal(f.counts.close, before.counts.close,
      'Reconnect must not close the shown model while its renewal is pending');
    assert.equal(f.counts.open, before.counts.open,
      'Reconnect must not open the shown conversation again while its renewal is pending');
    retained(f, before);
    retainedSpan(f, before);
    assert.equal(f.el('history-events').children.length > 0, true, 'The conversation is never blanked while it renews');
    f.wire.release('reconnect-first-read');
    await reconnecting;
    await f.pump(40);
    D.diagnose(child, f, before);
    // Success phase: every pre-Reconnect row and node is still resident, and Following is on.
    assert.equal(f.counts.close, before.counts.close,
      'Reconnect must not close the shown model (in-place renewal, never presentation)');
    assert.equal(f.counts.open, before.counts.open,
      'Reconnect must not open the shown conversation again');
    retained(f, before);
    assert.equal(f.model.snapshot().follow.on, true, 'Successful Reconnect follows the newest turn');
    assert.equal(f.model.snapshot().modelId, pending.modelId);
  });
});

test('U28 P4 resize stays in the reading adapter', async t => {
  const observers = [];
  const f = await fixture(t, {beforeCreate:(_context, dom) => {
    dom.doc.defaultView.ResizeObserver = class {
      constructor(callback) { this.callback = callback; this.nodes = []; observers.push(this); }
      observe(node) { this.nodes.push(node); }
      unobserve() {}
      disconnect() {}
    };
  }});
  const reading = observers.find(observer => observer.nodes.includes(f.el('history-viewport')));
  assert.ok(reading, 'The shell installed its real reading ResizeObserver');
  const before = capture(f);
  const start = f.requests.length;
  f.el('history-viewport').clientWidth = 641;
  reading.callback();
  await f.pump(10);
  assert.equal(f.requests.length, start, 'A width change reads no conversation');
  assert.equal(f.counts.open, before.counts.open, 'A width change opens no model');
  assert.equal(f.counts.close, before.counts.close, 'A width change closes no model');
  assert.equal(f.model.snapshot().modelId, before.modelId);
  assert.deepEqual([...f.model.snapshot().order], before.rows.map(row => row.key));
  for (const row of before.rows)
    assert.equal(f.api.state.rows.get(row.key)?.node, row.node, 'A width change keeps the mounted rows');
  assert.equal(f.api.state.readingWidth, 641, 'The reading adapter took the new width');

  // The Following half of the same callback stays in the adapter too.
  f.model.setFollow(true);
  const following = capture(f);
  f.el('history-viewport').clientWidth = 800;
  reading.callback();
  await f.pump(10);
  assert.equal(f.requests.length, start, 'Following a width change reads nothing');
  assert.equal(f.model.snapshot().modelId, following.modelId);
  assert.equal(f.counts.close, following.counts.close);
});

test('U28 P4 poll uses the current model reader and cadence', async t => {
  const f = await fixture(t);
  f.api.state.inventory = [];
  f.inventory('unavailable');
  const before = capture(f);
  f.advance();
  await f.api.poll();
  await f.pump(20);
  const reads = f.requests.slice(before.requestAt).filter(record => conversationRead(f, record));
  assert.ok(reads.length > 0, 'The due poll read the shown conversation');
  assert.ok(reads.every(record => {
    if (record.path === '/api/claude/events') return record.query.sessionRef === f.sample.descriptor.sessionRef;
    if (record.path === '/api/conversation/binding') return record.query.sessionKey === f.sample.sessionKey;
    return false;
  }), 'A poll read uses the selected binding, never an inventory row');
  assert.equal(f.model.snapshot().modelId, before.modelId);
  assert.equal(f.counts.close, before.counts.close);

  // A pending renewal is retried by the same poll through the model's own renewal.
  const g = await fixture(t);
  fresh(g);
  await gap(g, () => g.wire.plan({id:'poll-renewal', path:'/api/conversation/binding',
    hold:true, ignoreAbort:true}));
  await g.pump(20);
  await g.observe(() => held(g, 'poll-renewal'), 'the poll control renewal is pending');
  pendingRenewal(g);
  const kept = capture(g), resyncAt = g.counts.resync;
  g.advance();
  const polling = g.api.poll();
  await g.pump(10);
  assert.equal(g.counts.resync, resyncAt + 1, 'The poll retries the pending renewal through the model');
  g.wire.release('poll-renewal');
  await polling;
  await g.pump(20);
  assert.equal(g.counts.close, kept.counts.close, 'The renewal poll closes no model');
  retained(g, kept);
  assert.deepEqual([...g.model.snapshot().order], kept.rows.map(row => row.key));
});

test('U28 P4 visibility return keeps the attached model', async t => {
  const f = await fixture(t);
  const before = capture(f);
  f.advance();
  f.doc.hidden = true;
  const hiddenStart = f.requests.length;
  await f.api.poll();
  await f.pump(10);
  assert.equal(f.requests.length, hiddenStart, 'A hidden document issues no read');

  f.doc.hidden = false;
  f.doc.defaultView.frameElement.setAttribute('hidden', '');
  const frameStart = f.requests.length;
  await f.api.poll();
  await f.pump(10);
  assert.equal(f.requests.length, frameStart, 'A hidden frame issues no read');
  f.doc.defaultView.frameElement.removeAttribute('hidden');

  assert.equal(f.counts.close, before.counts.close, 'Hiding never closed the model');
  assert.equal(f.model.snapshot().modelId, before.modelId);
  for (const row of before.rows)
    assert.equal(f.api.state.rows.get(row.key)?.node, row.node, 'Hiding keeps every mounted row');

  for (const callback of f.viewListeners.get('pageshow') || []) callback({});
  f.advance();
  const returnStart = f.requests.length;
  await f.api.poll();
  await f.pump(20);
  assert.ok(f.requests.length > returnStart, 'The returning page resumes its cadence');
  assert.equal(f.model.snapshot().modelId, before.modelId);
  assert.equal(f.counts.close, before.counts.close);
  assert.deepEqual([...f.model.snapshot().order], before.rows.map(row => row.key));
  for (const row of before.rows)
    assert.equal(f.api.state.rows.get(row.key)?.node, row.node, 'The return keeps every mounted row');
});
