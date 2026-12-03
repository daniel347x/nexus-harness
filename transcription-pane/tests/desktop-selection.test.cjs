/* U23 desktop acceptance at the actual sessions.js, reader, model and presenter.
 * Product base: cf700978. The shared VM supplies mechanics and inert protocol
 * actors only. Pixel geometry is observed by the seven actual-frame companions.
 */
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const H = require('./conversation-harness.cjs');
const D = require('./u23-desktop-fixture.cjs');
const {fixture,capture,fresh,gap,complete,held,task,copy,retained,retainedSpan,
  pendingRenewal,noCompletion,retryAtPoll,bindingFailure,unchangedView} = D;
const {page,flush} = require('./u23-view-fixture.cjs');
const writerTurns = require('./fixtures/view-writer-turns.json');

function turnFor(f, row = f.api.state.session, seq = 11, extra = {}) {
  const source = [...f.wire.datasets.values()].find(sample =>
    sample.descriptor.sessionRef === row.sessionRef);
  const event = source?.events.find(event => event.seq === seq);
  return {session:{kind:'viewer', title:row.title, descriptor:{
    backend:row.backend === 'history' ? 'history' : row.backend === 'opencode' ? 'opencode' : 'claude',
    identity:f.api.identityOf(row), key:row.key || row.archived?.key,
    id:row.id, source:row.source, uuid:row.uuid, parentUuid:row.parentUuid,
    agentId:row.agentId, executionId:row.executionId, scopeLabel:row.scopes?.[0]?.label || 'main',
  }}, seq, uuid:event?.uuid || null, readOnly:true, ...extra};
}
function ordinaryAcquisition(request) {
  return request.path === '/api/conversation/binding' ||
    request.path === '/api/claude/sessions' && request.query.role !== 'Manager';
}
function noTargetSince(f, at) {
  assert.deepEqual(f.messages.slice(at).filter(message =>
    /target|use-target/.test(message.type || '') || message.type === 'hello'), [],
  'A read-only or superseded adapter emits no target handshake');
}
function loadedWords(f) {
  return f.model.snapshot().order.map(key => f.model.lookupRow(key).event.text);
}
function sameMountedView(f, before) {
  assert.equal(f.model.snapshot().viewId, before.viewId);
  assert.deepEqual(structuredClone(f.model.snapshot().binding), before.binding);
  assert.deepEqual(structuredClone(f.model.snapshot().coverage), before.coverage);
  assert.equal(f.el('history-viewport').scrollTop, before.scroll);
  for (const row of before.rows)
    assert.equal(f.api.state.rows.get(row.key)?.node, row.node, 'The mounted row remains attached');
}
function emitLaunchBrowse(f, uuid) {
  const event = {source:f.doc.defaultView.parent, origin:f.origin,
    data:{schemaVersion:1, type:'browse-session', uuid}};
  const listeners = f.viewListeners.get('message') || [];
  assert.ok(listeners.length, 'The actual shell installed its window message adapters');
  for (const listener of listeners) listener(event);
}
async function showPeer(f, options = {}) {
  f.api.state.inventory = [];
  return f.api.showTurn(turnFor(f, f.peer.descriptor, 11, options));
}

test('U23-P4 · same-view Programs reselect preserves the attached model and reading place', async t => {
  const f = await fixture(t, {rows:531, references:true});
  const before = capture(f), order = [...f.model.snapshot().order];
  await f.api.browse(f.api.state.session, f.api.state.scope);
  assert.equal(f.counts.close, before.counts.close, 'Reselecting the shown Programs row never resets');
  assert.equal(f.counts.open, before.counts.open, 'Reselect attaches the already-open model');
  sameMountedView(f, before);
  assert.deepEqual([...f.model.snapshot().order], order);
  assert.deepEqual(copy(f.model.snapshot().follow), before.follow);
});

test('U23-P4 · an explicit Reload remains a new open of the same conversation', async t => {
  const f = await fixture(t, {rows:220});
  const before = capture(f), identity = f.api.identityOf(f.api.state.session);
  await f.api.browse(f.api.state.session, f.api.state.scope, null, {reload:true});
  assert.equal(f.counts.open, before.counts.open + 1);
  assert.equal(f.api.identityOf(f.api.state.session), identity);
});

test('U23-P4 · family choice retains the synchronous E1 target path before history settles', async t => {
  const f = await fixture(t, {source:'host-replay', rows:220, references:true});
  f.api.state.viewOnly = null;
  f.wire.plan({id:'family-choice-history', path:'/api/claude/events',
    match:request => request.query.sessionRef === f.peer.descriptor.sessionRef,
    hold:true, ignoreAbort:true});
  const messages = f.messages.length;
  f.api.u23Fixture.openManagerRow(copy(f.peer.descriptor));
  assert.equal(f.api.state.session.executionId, f.peer.descriptor.executionId,
    'The existing family/Programs choice reaches browse in its press task');
  assert.ok(f.messages.slice(messages).some(message => message.type === 'hello'),
    'The same existing target handshake begins before the first history reply');
  await f.observe(() => held(f, 'family-choice-history'), 'The family choice reached its held page');
  f.wire.release('family-choice-history');
  await f.pump();
});

test('U23-P4 · independent desktop tabs and a remounted page do not share an opener', async t => {
  const left = await fixture(t, {rows:220}), right = await fixture(t, {rows:220});
  const hold = 'left-old-page';
  left.wire.plan({id:hold, path:'/api/claude/events',
    match:request => request.query.sessionRef === left.peer.descriptor.sessionRef,
    hold:true, ignoreAbort:true});
  const old = left.api.browse(copy(left.peer.descriptor), null, null, {readOnly:true});
  await left.observe(() => held(left, hold), 'Left tab opened its held conversation');
  await right.api.browse(copy(right.peer.descriptor), null, null, {readOnly:true});
  const chosen = capture(right), words = loadedWords(right);
  const remounted = await fixture(t, {rows:220});
  left.wire.release(hold);
  await old;
  sameMountedView(right, chosen);
  assert.deepEqual(loadedWords(right), words);
  assert.equal(remounted.api.state.session.uuid, remounted.sample.descriptor.uuid);
});

test('U23-P5 · full desktop descriptors retain canonical identity role and program', async t => {
  const f = await fixture(t, {rows:220, references:true,
    prepare:sample => { sample.descriptor.program = 'ABC123'; }});
  const descriptor = f.api.u23Fixture.descriptorOf(f.api.state.session);
  assert.equal(descriptor.sessionKey, f.sample.sessionKey);
  assert.equal(descriptor.viewId, 'host:' + f.sample.sessionKey + ':main:');
  assert.equal(descriptor.program, 'ABC123');
  assert.equal(descriptor.roleFacts.role, 'Manager');
  assert.equal(descriptor.roleFacts.isManager, true);
  assert.equal(descriptor.backend, 'claude');
});

test('U23-P5 · OpenCode inventory role and program survive without Send validation', async t => {
  const f = await fixture(t, {rows:220});
  const row = {id:'ses_recorded0001', backend:'opencode', kind:'manager', role:'Manager',
    manager:true, program:'ABC123', title:'Recorded Manager'};
  const session = f.api.openCodeSession(row);
  assert.equal(session.role, 'Manager');
  assert.equal(session.kind, 'manager');
  assert.equal(session.program, 'ABC123');
  assert.equal(session.manager, null, 'Read facts are not Send validation');
  assert.equal(f.api.managerConversation(session), true);
  const nonManager = {...session, role:'worker', kind:'worker', ocRole:'manager',
    manager:{capabilities:{send:true}}, displayRole:'manager'};
  assert.equal(f.api.managerConversation(nonManager), false,
    'Recorded role wins over display hints and validated Send capability');
});

test('U23-P5 · a Manager claim does not become an ocRole through the real adapter', async t => {
  const f = await fixture(t, {rows:220});
  const session = f.api.openCodeSession({id:'ses_claimonly0001', manager:true});
  assert.equal(session.managerClaim, 'row', 'The family and validation claim is retained');
  assert.equal(session.ocRole, null, 'The claim is not synthesized into a recorded role');
  assert.equal(f.api.managerConversation(session), false);
});

test('U23-P5 · recorded role takes precedence over a Manager-looking desktop label', async t => {
  const f = await fixture(t, {rows:220});
  const fake = {...f.sample.descriptor, role:'worker', displayRole:'manager',
    title:'Manager-Session-999', sessionLabel:'Manager-Session-999', label:'Manager'};
  assert.equal(f.api.managerConversation(fake), false);
  assert.equal(f.api.managerConversation({...fake, role:null, displayRole:null}), false);
  assert.equal(f.api.managerConversation({...fake, role:'Manager', agentId:'child',
    parentUuid:fake.uuid}), false, 'A recorded child is never the main Manager');
});

test('U23-P5 · History and Programs open messages already preserve recorded facts', async t => {
  const f = await fixture(t, {source:'history', rows:220, references:true,
    prepare:sample => { sample.descriptor.role = 'Manager'; sample.descriptor.program = 'ABC123'; }});
  const row = copy(f.sample.descriptor);
  f.api.state.inventory = [row];
  f.api.state.archive = {claude:[row], opencode:[], units:[]};
  const session = f.api.u23Fixture.historySession(row);
  const message = f.api.u23Fixture.historyOpen(session);
  assert.equal(session.role, 'Manager');
  assert.equal(session.program, 'ABC123');
  assert.equal(session.targetRef, null);
  assert.ok(message, 'The actual Programs History message is available');
  assert.equal(message.backend, 'history');
  assert.equal(message.role, 'Manager');
  assert.equal(message.program, 'ABC123');
  assert.equal(f.api.managerConversation(session), true);
  const live = {...row, archived:undefined, source:'host', role:'Manager'};
  const liveMessage = f.api.u23Fixture.claudeOpen(live, 'Recorded title');
  assert.equal(liveMessage.role, 'Manager');
  assert.equal(liveMessage.program, 'ABC123');
});

for (const historyMode of [false, true]) test(
  'U23-P6 · old host writer outside the sidebar opens exactly' + (historyMode ? ' in History mode' : ''),
  async t => {
    const f = await fixture(t, {source:'host-replay', rows:531});
    f.api.state.inventory = [];
    if (historyMode) f.api.state.archive = {status:'complete', units:[]};
    f.inventory('unavailable');
    const start = f.requests.length, messages = f.messages.length;
    const opened = await showPeer(f);
    assert.equal(opened, true, 'CV-14: valid old writer handles do not need a sidebar row');
    assert.equal(f.api.state.session.uuid, f.peer.descriptor.uuid);
    assert.ok(loadedWords(f).some(text => text?.includes('fixture topic 11.')));
    const reads = f.requests.slice(start);
    assert.ok(reads.some(request => request.path === '/api/conversation/binding' &&
      request.query.sessionKey === f.peer.sessionKey));
    assert.equal(reads.some(request => request.path === '/api/claude/sessions'), false);
    assert.equal(reads.some(request => request.path === '/api/claude/subagents'), false);
    assert.ok(reads.some(request => request.path === '/api/claude/events' &&
      request.query.sessionRef === f.peer.descriptor.sessionRef &&
      request.query.scopeRef === f.peer.descriptor.scopes[0].scopeRef));
    noTargetSince(f, messages);
  });

test('U23-P6 · a non-readOnly View turn still keeps the desktop target and words', async t => {
  const f = await fixture(t, {source:'host-replay', rows:220});
  const storage = H.makeStorage({pane_draft_v1:'  Full unsent desktop words 雪  ',
    pane_originals_v1:'The full original is still here.'});
  f.doc.defaultView.localStorage = storage;
  f.api.state.inventory = [copy(f.peer.descriptor)];
  const before = storage.snapshot(), messages = f.messages.length;
  const beforeData = new Map(storage.data);
  assert.equal(await f.api.showTurn(turnFor(f, f.peer.descriptor, 11, {readOnly:false})), true);
  noTargetSince(f, messages);
  const others = map => [...map].filter(([key]) => key !== 'pane_sidebar_sections');
  assert.deepEqual(others(storage.data), others(beforeData));
  assert.equal(storage.getItem('pane_draft_v1'), '  Full unsent desktop words 雪  ');
  assert.equal(storage.getItem('pane_originals_v1'), 'The full original is still here.');
  assert.equal(f.api.state.viewOnly, f.api.identityOf(f.peer.descriptor));
});

test('U23-P6 · an old native child opens its own exact identity without a parent list gate', async t => {
  const f = await fixture(t, {source:'host-replay', rows:220, prepare:sample => {
    const parent = sample.descriptor.uuid;
    Object.assign(sample.descriptor, {role:'subagent', displayRole:'subagent',
      parentUuid:parent, agentId:'old-child', title:'An old native child'});
    sample.sessionKey += '/agent-old-child';
  }});
  const child = copy(f.sample.descriptor);
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  f.api.state.inventory = [];
  f.inventory('unavailable');
  const start = f.requests.length;
  assert.equal(await f.api.showTurn(turnFor(f, child, 11)), true);
  assert.equal(f.api.state.session.agentId, 'old-child');
  assert.equal(f.api.state.session.parentUuid, child.parentUuid);
  assert.equal(f.api.conversationKey(), f.sample.sessionKey);
  assert.equal(f.api.managerConversation(f.api.state.session), false);
  const reads = f.requests.slice(start);
  assert.ok(reads.some(request => request.path === '/api/conversation/binding' &&
    request.query.projection === 'native' && request.query.sessionKey === f.sample.sessionKey));
  assert.equal(reads.some(request => request.path === '/api/claude/sessions' ||
    request.path === '/api/claude/subagents'), false);
});

test('U23-P6 · a real History turn opens its archived copy exactly without a descriptor key', async t => {
  const f = await fixture(t, {source:'history', rows:531});
  const event = f.data.events.find(event => event.seq === 11);
  const source = f.model.lookupRow(event.uuid);
  assert.ok(source, 'The archived source row is mounted before View captures its turn');
  // Capture the actual producer, not turnFor's hand-built History descriptor.
  const turn = copy(f.api.turnAt(f.api.state.rows.get(source.key).node));
  assert.ok(turn, 'The real desktop turnAt producer captured the archived row');
  const descriptor = turn.session.descriptor;
  assert.equal(descriptor.backend, 'claude');
  assert.equal(descriptor.identity, 'history:' + f.sample.sessionKey);
  assert.equal(Object.hasOwn(descriptor, 'key'), false);
  assert.equal(turn.seq, event.seq);
  assert.equal(turn.uuid, event.uuid);

  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  f.api.state.inventory = [];
  f.inventory('unavailable');
  const storage = H.makeStorage({pane_draft_v1:'  Full unsent History Show words 雪  ',
    pane_originals_v1:'The full original stays with the selected Manager.'});
  f.doc.defaultView.localStorage = storage;
  const before = storage.snapshot(), start = f.requests.length, messages = f.messages.length;
  const opened = await f.api.showTurn(turn);
  const reads = f.requests.slice(start);
  t.diagnostic(JSON.stringify({descriptor, opened, notice:f.el('sessions-notice').textContent,
    requests:reads.map(({path, method, query, status}) => ({path, method, query, status}))}));
  assert.deepEqual(reads.filter(request => request.path === '/api/conversation/binding')
    .map(({method, query}) => ({method, projection:query.projection,
      sessionKey:query.sessionKey, scope:query.scope})),
  [{method:'GET', projection:'history', sessionKey:f.sample.sessionKey, scope:'main'}],
  'T17: the producer identity requires one exact History binding read, with no descriptor key');
  assert.equal(opened, true, 'The archived copy opens even when the sidebar is unavailable');
  assert.equal(f.api.state.session.backend, 'history');
  assert.equal(f.api.state.session.key, f.sample.sessionKey);
  assert.equal(f.api.identityOf(f.api.state.session), descriptor.identity);
  assert.equal(f.api.state.viewOnly, descriptor.identity);
  const binding = f.model.snapshot().binding;
  assert.equal(binding.projection, 'history');
  assert.equal(binding.sessionKey, f.sample.sessionKey);
  assert.equal(binding.sessionRef, f.data.descriptor.sessionRef);
  assert.equal(binding.scopeRef, f.data.descriptor.scopes[0].scopeRef);
  const landed = f.model.lookupRow(turn.uuid);
  assert.ok(landed, 'The exact archived row is resident after Show');
  assert.equal(landed.seq, turn.seq);
  assert.equal(landed.event.text, event.text);
  assert.deepEqual([...f.api.state.rows].filter(([, row]) =>
    row.node.classList.contains('reveal-flash')).map(([key]) => key), [landed.key],
  'Only the captured archived row is flashed');
  assert.ok(reads.some(request => request.path === '/api/history/events' &&
    request.query.key === f.sample.sessionKey));
  assert.equal(reads.some(request => ['/api/history/sessions', '/api/claude/sessions',
    '/api/claude/subagents', '/api/claude/events', '/api/opencode/events'].includes(request.path)), false,
  'History Show reads neither an inventory nor a live copy');
  noTargetSince(f, messages);
  assert.deepEqual(storage.snapshot().entries, before.entries);
});

test('U23-P6 · an older stamped Show cannot take a newer desktop press', async t => {
  const f = await fixture(t, {source:'host-replay', rows:220});
  const oldStamp = f.now();
  f.advance(10);
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  const chosen = capture(f), count = f.requests.length;
  const result = await f.api.showTurn(turnFor(f, f.sample.descriptor, 11, {pressedAt:oldStamp}));
  assert.equal(result, false);
  sameMountedView(f, chosen);
  assert.equal(f.requests.length, count, 'An older browser press begins no acquisition');
});

test('U23-P6 · reversed cold Show cannot open A after the later B choice', async t => {
  const f = await fixture(t, {source:'host-replay', rows:531});
  f.api.state.inventory = [];
  f.wire.plan({id:'cold-show-acquisition', match:ordinaryAcquisition, hold:true, ignoreAbort:true});
  const old = showPeer(f);
  await f.observe(() => held(f, 'cold-show-acquisition'), 'Cold A Show reached an acquisition read');
  f.advance(10);
  await f.api.browse(copy(f.sample.descriptor), null, null, {readOnly:true});
  const chosen = capture(f), words = loadedWords(f);
  f.wire.release('cold-show-acquisition');
  await old;
  await f.pump();
  sameMountedView(f, chosen);
  assert.deepEqual(loadedWords(f), words);
  noTargetSince(f, chosen.messageAt);
});

test('U23-P6 · a held jump cannot scroll or flash the conversation chosen afterward', async t => {
  const f = await fixture(t, {rows:531, full:false});
  f.wire.plan({id:'old-jump-page', path:'/api/claude/events', lane:'read',
    hold:true, ignoreAbort:true});
  const old = f.api.showTurn(turnFor(f, f.sample.descriptor, 11));
  await f.observe(() => held(f, 'old-jump-page'), 'A jump reached its held page');
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  const chosen = capture(f), words = loadedWords(f);
  f.wire.release('old-jump-page');
  await old;
  await f.pump();
  sameMountedView(f, chosen);
  assert.deepEqual(loadedWords(f), words);
  assert.ok([...f.api.state.rows.values()].every(row => !row.node.classList.contains('reveal-flash')));
});

test('U23-P6 · failed exact Show retains the current rows and says why', async t => {
  for (const outcome of ['missing', 'unavailable']) await t.test(outcome, async child => {
    const f = await fixture(child, {source:'host-replay', rows:220});
    f.api.state.inventory = [];
    f.inventory('unavailable');
    f.wire.plan({path:'/api/conversation/binding', status:outcome === 'missing' ? 404 : 503,
      reply:bindingFailure(outcome, 'Fixture binding ' + outcome)});
    const before = capture(f);
    assert.equal(await showPeer(f), false);
    sameMountedView(f, before);
    const notice = f.el('sessions-notice').textContent;
    assert.match(notice, outcome === 'missing' ? /not available any more/ : /could not be opened/);
    assert.doesNotMatch(notice, /not listed/);
  });
});

test('U23-P6 · both real View producers add pressedAt to the one server turn grammar', async t => {
  const f = await fixture(t, {rows:220, prepare:sample => {
    Object.assign(sample.events[139], {kind:'assistant', text:'Exact writer source row.',
      uuid:'uuid-139', rowId:'uuid-139'});
  }});
  const delivered = [], source = copy(writerTurns.desktop);
  const around = {opcShowTurn:turn => {
    delivered.push(copy(turn));
    return f.api.showTurn(turn);
  }};
  const p = page({embedded:true, around, storage:H.makeStorage()});
  p.win.Date = f.context.Date;
  await flush();
  await p.api.openHandle('[ap:LEAF01]');
  await p.api.history().settled();
  p.setWriter(() => ({status:200, body:{found:true, turn:source}}));
  const pressed = f.now();
  assert.equal(await p.api.findWriter(), true);
  assert.equal(delivered[0].pressedAt, pressed);
  const {pressedAt, ...rest} = delivered[0];
  assert.deepEqual(rest, source);
  f.advance(20);
  await p.api.openHandle('[ap:TURN01]', 'node', {from:'outside', where:'Conversation', turn:source});
  await p.api.history().settled();
  p.el('g-pos-turn').click();
  await flush();
  assert.equal(delivered[1].pressedAt, f.now());
  const {pressedAt:secondStamp, ...second} = delivered[1];
  assert.deepEqual(second.session.descriptor, source.session.descriptor);
  assert.equal(second.session.title, source.session.title);
  assert.equal(second.session.kind, source.session.kind);
  for (const field of ['seq', 'uuid', 'call', 'part'])
    assert.equal(second[field] ?? null, source[field] ?? null, field);
});

test('U23-P6 · a late Find-the-writer reply cannot cover a newer page choice', async t => {
  const f = await fixture(t, {rows:220}), delivered = [];
  const p = page({embedded:true, around:{opcShowTurn:turn => {
    delivered.push(copy(turn));
    return f.api.showTurn(turn);
  }}});
  p.win.Date = f.context.Date;
  await flush();
  await p.api.openHandle('[ap:LEAF01]');
  let release;
  p.setWriter(() => new Promise(resolve => { release = resolve; }));
  const old = p.api.findWriter(), pressed = f.now();
  await task();
  f.advance(10);
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  const chosen = capture(f);
  release({status:200, body:{found:true, turn:copy(writerTurns.desktop)}});
  await old;
  assert.equal(delivered[0].pressedAt, pressed);
  sameMountedView(f, chosen);
});

test('U23-P7 · resident exact-key Show uses no discovery or inventory read', async t => {
  const f = await fixture(t, {rows:220, itemStars:true});
  const row = f.model.snapshot().order.map(key => f.model.lookupRow(key))
    .find(row => row.event.star?.key && row.event.kind === 'assistant');
  const start = f.requests.length, messages = f.messages.length;
  assert.equal(await f.api.showStar(row.event.star.key, {label:{program:'ABC123'}}), true);
  assert.equal(f.requests.length, start);
  noTargetSince(f, messages);
  assert.equal(f.api.state.rows.get(row.key).node.classList.contains('reveal-flash'), true);
});

test('U23-P7 · a cold host star uses exact binding while the inventory is unavailable', async t => {
  const f = await fixture(t, {rows:531, itemStars:true,
    prepare:sample => { sample.descriptor.program = 'REC123'; }});
  const event = f.data.events.find(event => event.seq === 11);
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  f.api.state.inventory = [];
  f.inventory('unavailable');
  const start = f.requests.length, messages = f.messages.length;
  const result = await f.api.showStar(event.star.key, {label:{program:'SAVED1', title:'Saved source'}});
  assert.equal(result, true);
  assert.equal(f.api.state.session.uuid, f.sample.descriptor.uuid);
  assert.equal(f.api.state.session.program, 'REC123', 'The binding program beats the saved fallback');
  const reads = f.requests.slice(start);
  assert.ok(reads.some(request => request.path === '/api/conversation/binding'));
  assert.equal(reads.some(request => request.path === '/api/claude/sessions'), false);
  assert.equal(reads.some(request => request.path === '/api/claude/subagents'), false);
  noTargetSince(f, messages);
});

test('U23-P7 · a native star keeps its saved program when exact binding has none', async t => {
  const f = await fixture(t, {source:'host-replay', rows:220, itemStars:true});
  const event = f.data.events.find(event => event.seq === 11);
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  f.api.state.inventory = [];
  f.inventory('unavailable');
  const opened = await f.api.showStar(event.star.key, {label:{program:'SAVE01'}});
  assert.equal(opened, true);
  assert.equal(f.api.state.session.program, 'SAVE01');
  assert.equal(f.api.managerConversation(f.api.state.session), false,
    'Truthful native binding unknown does not turn into a Manager');
});

test('U23-P7 · History opened by Show retains its recorded role and saved program fallback', async t => {
  let archivedRow;
  const f = await fixture(t, {source:'history', rows:220, itemStars:true,
    prepare:sample => {
      sample.descriptor.role = 'Manager';
      delete sample.descriptor.program;
      archivedRow = copy(sample.descriptor);
    },
    transport:record => record.path === '/api/history/sessions' ?
      new Response(JSON.stringify({schemaVersion:1, backend:'history', status:'complete',
        claude:[archivedRow], opencode:[], missing:[]})) : undefined});
  const event = f.data.events.find(event => event.seq === 11);
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  const opened = await f.api.showStar(event.star.key, {label:{program:'SAVE02'}});
  assert.equal(opened, true);
  assert.equal(f.api.state.session.backend, 'history');
  assert.equal(f.api.state.session.program, 'SAVE02');
  assert.equal(f.api.state.session.role, 'Manager');
  assert.equal(f.api.managerConversation(f.api.state.session), true);
});

test('U23-P7 · a late launch inventory response cannot browse after B', async t => {
  const f = await fixture(t, {rows:220});
  f.api.state.inventory = [];
  f.wire.plan({id:'launch-browse-list', path:'/api/claude/sessions',
    match:request => request.query.role !== 'Manager', hold:true, ignoreAbort:true});
  emitLaunchBrowse(f, f.sample.descriptor.uuid);
  await f.observe(() => held(f, 'launch-browse-list'), 'The real launch adapter reached its allowed list read');
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  const chosen = capture(f), words = loadedWords(f);
  f.wire.release('launch-browse-list');
  await f.pump(40);
  sameMountedView(f, chosen);
  assert.deepEqual(loadedWords(f), words);
  assert.equal(f.counts.open, chosen.counts.open, 'The old launch result never begins another open');
});

test('U23-P8 · selected reconnect reacquires exact named-scope handles without a list', async t => {
  for (const source of ['host-stored', 'host-replay']) await t.test(source, async child => {
    const f = await fixture(child, {source, scope:'named branch', rows:220});
    const identity = f.sample.sessionKey;
    fresh(f, null, {generation:7});
    f.inventory('unavailable');
    const start = f.requests.length;
    await f.api.reconnect();
    const reads = f.requests.slice(start);
    assert.ok(reads.some(request => request.path === '/api/conversation/binding' &&
      request.query.sessionKey === identity && request.query.scope === 'named branch'));
    assert.equal(reads.some(request => request.path === '/api/claude/sessions'), false);
    assert.equal(f.api.state.session.sessionRef, f.data.descriptor.sessionRef);
    assert.equal(f.api.state.scope.scopeRef, f.data.descriptor.scopes.find(scope => scope.label === 'named branch').scopeRef);
  });
});

test('U23-P8 · failed exact renewal has no misleading list result to publish', async t => {
  // Moved from U22-A20: the retained-view oracle stays, and the unreachable
  // legacy-list premise becomes this piece's discriminating absence assertion.
  const f = await fixture(t, {rows:220}), before = capture(f);
  await f.api.list();
  fresh(f);
  f.inventory('misleading');
  const start = f.requests.length;
  await gap(f, () => f.wire.plan({path:'/api/conversation/binding', status:503,
    reply:bindingFailure('unavailable', 'Fixture exact lookup is temporarily unavailable')}));
  await f.pump(20);
  retained(f, before);
  retainedSpan(f, before);
  pendingRenewal(f);
  noCompletion(f);
  noTargetSince(f, before.messageAt);
  const lists = f.requests.slice(start).filter(request => request.path === '/api/claude/sessions' &&
    request.query.role !== 'Manager');
  f.inventory('normal');
  await retryAtPoll(f);
  await complete(f);
  retained(f, before);
  assert.equal(lists.length, 0, 'A non-ok binding cannot fall back to any sidebar list');
});

test('U23-P8 · failed binding has no legacy list continuation after B is chosen', async t => {
  // Moved from U22-A26's list arm. Hold the real exact read instead of waiting
  // for a request whose very existence is now forbidden.
  const f = await fixture(t, {rows:220});
  fresh(f);
  await gap(f, () => f.wire.plan({id:'renewal-before-B', path:'/api/conversation/binding',
    hold:true, ignoreAbort:true, status:503,
    reply:bindingFailure('unavailable', 'Fixture exact acquisition failed')}));
  await f.observe(() => held(f, 'renewal-before-B'), 'A renewal is held at its actual binding read');
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  const chosen = capture(f), version = f.model.snapshot().version, start = f.requests.length;
  f.wire.release('renewal-before-B');
  await f.pump(40);
  unchangedView(f, chosen, version);
  assert.equal(f.requests.slice(start).some(request => request.path === '/api/claude/sessions' &&
    request.query.role !== 'Manager'), false);
});

test('U23-P8 · reconnect A cannot publish while the later B press is still acquiring', async t => {
  const f = await fixture(t, {rows:220});
  f.api.state.inventory = [];
  f.wire.plan({id:'reconnect-A-first', match:ordinaryAcquisition, hold:true, ignoreAbort:true});
  const reconnecting = f.api.reconnect();
  await f.observe(() => held(f, 'reconnect-A-first'), 'Reconnect allocated A before its acquisition reply');
  f.wire.plan({id:'choose-B-next', match:ordinaryAcquisition, hold:true, ignoreAbort:true});
  const showingB = showPeer(f);
  await f.observe(() => held(f, 'choose-B-next'), 'The later B press has not published its view yet');
  const waiting = capture(f);
  f.wire.release('reconnect-A-first');
  await f.pump(40);
  const afterA = capture(f), messages = f.messages.slice(waiting.messageAt);
  f.wire.release('choose-B-next');
  await Promise.allSettled([reconnecting, showingB]);
  await f.pump(20);
  assert.equal(afterA.counts.open, waiting.counts.open,
    'CV-23: A cannot reopen merely because B has not finished binding yet');
  assert.equal(afterA.counts.close, waiting.counts.close);
  assert.deepEqual(messages.filter(message => message.type === 'hello' ||
    /target|use-target/.test(message.type || '')), []);
  assert.equal(f.api.state.session.uuid, f.peer.descriptor.uuid);
});

test('U23-P8 · a model renewal captures its press intent across A to B to A', async t => {
  const f = await fixture(t, {rows:220, references:true,
    prepare:sample => { sample.descriptor.program = 'FIRST1'; }});
  const owner = f.api.u23Fixture.selection();
  assert.ok(owner, 'The actual desktop model must use the U23 selection owner');
  f.wire.plan({id:'old-A-binding', path:'/api/conversation/binding', hold:true, ignoreAbort:true});
  const old = f.configs[0].reader.resolveBinding(
    {projection:'host', sessionKey:f.sample.sessionKey}, {scope:'main'});
  await f.observe(() => held(f, 'old-A-binding'), 'The actual model reader closure reached exact renewal');
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  const newest = {...copy(f.sample.descriptor), program:'NEWAAA', title:'A chosen after B'};
  await f.api.browse(newest, null, null, {readOnly:true});
  const chosen = owner.snapshot().descriptor;
  const obsolete = H.makeBindingReply({...f.sample, descriptor:{...f.sample.descriptor, program:'OLD111'}},
    {projection:'host', sessionKey:f.sample.sessionKey, scope:'main'});
  f.wire.release('old-A-binding', {reply:obsolete});
  await old;
  assert.equal(owner.snapshot().descriptor, chosen);
  assert.equal(owner.snapshot().descriptor.program, 'NEWAAA');
});

test('U23-P8 · a refused stale View arrival leaves a newer pending jump current', async t => {
  for (const staleArrival of [false, true]) await t.test(
    staleArrival ? 'a refused older arrival leaves the current jump alone' : 'control: the jump lands without an older arrival',
    async child => {
      const f = await fixture(child, {rows:531, full:false});
      const staleStamp = f.now();
      f.advance(10);
      f.wire.plan({id:'current-jump', path:'/api/claude/events', lane:'read',
        hold:true, ignoreAbort:true});
      const turn = turnFor(f, f.api.state.session);
      const current = f.api.showTurn(turn);
      await f.observe(() => held(f, 'current-jump'), 'The newer deliberate jump is pending');
      if (staleArrival)
        assert.equal(await f.api.showTurn(turnFor(f, f.peer.descriptor, 11,
          {pressedAt:staleStamp})), false);
      f.wire.release('current-jump');
      const landed = await current;
      const flashed = [...f.api.state.rows].filter(([, row]) =>
        row.node.classList.contains('reveal-flash'));
      child.diagnostic(JSON.stringify({landed, flashed:flashed.length,
        session:f.api.identityOf(f.api.state.session)}));
      assert.equal(landed, true, 'The rejected older arrival must not take the current navigation token');
      const row = f.model.lookupRow(turn.uuid);
      assert.ok(row, 'The current Show reaches its exact source row');
      assert.deepEqual(flashed.map(([key]) => key), [row.key], 'Only the current source row flashes');
      const viewport = f.el('history-viewport'), box = flashed[0][1].node.getBoundingClientRect();
      assert.equal(box.top + box.height / 2,
        viewport.getBoundingClientRect().top + viewport.clientHeight / 2,
        'The current source row is centred in the fixture viewport');
    });
});

// U41 P6 rider (CV-284/CV-285) at the actual sessions.js. The successor link, the archived
// child link and a starred Show are exercised through their rendered callbacks and the U23
// fixture's real endpoint actors. Product base 527645fb is unfixed: each red below is the
// missing press intent or the History-only guard, never a fixture error.

test('U41 P6 · CV-284 a late successor-list answer cannot replace a newer choice', async t => {
  const successor = H.makeScaleFixture({source:'host-stored', rows:40, seed:'u41-p6-successor'});
  const successorUuid = '5'.repeat(8) + '-' + '5'.repeat(4) + '-4555-8555-' + '5'.repeat(12);
  Object.assign(successor.descriptor, {uuid:successorUuid, sessionRef:'u41_p6_successor_session',
    scopeRef:'u41_p6_successor_scope', executionId:'cc-' + successorUuid, targetRef:'P'.repeat(32),
    storeRef:'Q'.repeat(32), title:'Live successor Manager', role:'Manager', displayRole:'manager',
    lifecycle:'live', state:'ready', cwd:'/fixture/conversation',
    scopes:[{label:'main', scopeRef:'u41_p6_successor_scope'}],
    capabilities:{nativeInput:true, controls:true, history:true, subagents:false}});
  successor.sessionKey = 'claude:cc-' + successorUuid;
  successor.viewId = 'host-stored:' + successor.sessionKey;
  const f = await fixture(t, {rows:220, references:true, prepare:sample => Object.assign(sample.descriptor, {
    lifecycle:'ended', state:'exited',
    successor:{executionId:'cc-' + successorUuid, title:'Live successor Manager', cwd:'/fixture/conversation'},
  })});
  f.wire.datasets.set('u41-p6-successor', successor);
  const link = f.el('history-successor');
  assert.equal(link.hidden, false);
  assert.match(link.textContent, /Select live Manager: Live successor Manager/);
  assert.equal(f.api.state.inventory.length, 0, 'the successor summary has no inventory row yet');
  f.wire.plan({id:'u41-successor-list', path:'/api/claude/sessions',
    match:request => request.query.role !== 'Manager', hold:true, ignoreAbort:true});
  const listStart = f.requests.length;
  link.onclick();
  await f.observe(() => held(f, 'u41-successor-list'), 'The successor link reached its held inventory list');
  f.advance(5);
  await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
  const owner = f.api.u23Fixture.selection();
  const chosen = capture(f), chosenWords = loadedWords(f);
  const chosenDescriptor = owner.snapshot().descriptor;
  const chosenDestination = structuredClone(owner.snapshot().destination);
  f.wire.release('u41-successor-list');
  await f.pump(40);
  const listRequest = f.requests.slice(listStart).find(request =>
    request.path === '/api/claude/sessions' && request.query.role !== 'Manager');
  assert.equal(listRequest?.status, 200, 'the late inventory answer was delivered');
  assert.ok(listRequest.reply.sessions.some(row => row.executionId === successor.descriptor.executionId),
    'the late answer named the successor row the old callback would browse');
  assert.ok(f.api.state.inventory.some(row => row.executionId === successor.descriptor.executionId),
    'the late answer landed in the inventory');
  sameMountedView(f, chosen);
  assert.deepEqual(loadedWords(f), chosenWords);
  assert.equal(f.api.state.session.sessionRef, f.peer.descriptor.sessionRef);
  assert.equal(f.api.identityOf(f.api.state.session), 'native:windows-history:' + f.peer.descriptor.uuid);
  assert.equal(f.counts.open, chosen.counts.open);
  assert.equal(f.counts.close, chosen.counts.close);
  const after = owner.snapshot();
  assert.equal(after.descriptor, chosenDescriptor, 'the newer choice keeps its descriptor');
  assert.deepEqual(structuredClone(after.destination), chosenDestination, 'the late answer changes no Send destination');
  noTargetSince(f, chosen.messageAt);
  assert.deepEqual(f.requests.slice(chosen.requestAt).filter(request => request.path === '/api/claude/events' &&
    request.query.sessionRef === successor.descriptor.sessionRef), [],
  'the late successor answer never begins the successor conversation');

  // Current-click control: with no newer choice, the same press still opens the resolved successor.
  await f.api.browse(copy(f.sample.descriptor), null, null, {readOnly:true});
  f.api.state.inventory = [];
  f.wire.plan({id:'u41-successor-current', path:'/api/claude/sessions',
    match:request => request.query.role !== 'Manager', hold:true, ignoreAbort:true});
  f.el('history-successor').onclick();
  await f.observe(() => held(f, 'u41-successor-current'), 'The current successor press reached its held inventory list');
  f.wire.release('u41-successor-current');
  await f.observe(() => f.api.state.session?.sessionRef === successor.descriptor.sessionRef,
    'The current successor press opens the resolved successor');
  await f.pump(20);
  assert.equal(f.api.identityOf(f.api.state.session), 'host:' + successor.descriptor.executionId);
});

test('U41 P6 · CV-284 a late archived-child lookup cannot replace a newer choice', async t => {
  const childUuid = 'a'.repeat(8) + '-aaaa-4aaa-8aaa-' + 'a'.repeat(12);
  const childKey = 'claude:cc-' + childUuid;
  const childData = H.makeScaleFixture({source:'history', rows:12, seed:'u41-p6-archived-child'});
  Object.assign(childData.descriptor, {uuid:childUuid, sessionRef:'u41_p6_child_session',
    scopeRef:'u41_p6_child_scope', title:'Archived child conversation',
    scopes:[{label:'main', scopeRef:'u41_p6_child_scope'}],
    archived:{key:childKey, archivedAt:1792001000, prunedAt:null}, key:childKey});
  childData.sessionKey = childKey;
  childData.viewId = 'history:' + childKey;
  const foundReply = {schemaVersion:1, backend:'history', claude:[copy(childData.descriptor)],
    opencode:[], missing:[]};
  const missingReply = {schemaVersion:1, backend:'history', claude:[], opencode:[], missing:[childKey]};
  let callSeq = null;
  const archivedFixture = async child => {
    const f = await fixture(child, {source:'history', rows:220, prepare:sample => {
      const holder = [...sample.events].reverse().find(event => event.calls?.length);
      callSeq = holder.seq;
      Object.assign(holder.calls[0], {childKey});
    }});
    f.wire.datasets.set('u41-p6-archived-child', copy(childData));
    return f;
  };
  const childLinkOf = f => {
    const row = [...f.api.state.rows.values()].find(candidate =>
      candidate.seq === callSeq && candidate.calls?.some(call => call.child));
    assert.ok(row, 'the archived call row is mounted with its child link');
    return row.calls.find(call => call.child).child;
  };
  for (const arm of ['found', 'missing', 'rejected']) await t.test(arm, async child => {
    const f = await archivedFixture(child);
    const link = childLinkOf(f);
    assert.match(link.textContent, /↳ Open child conversation ·/);
    f.wire.plan({id:'u41-archived-child', path:'/api/history/sessions',
      match:request => request.query.keys === childKey, hold:true, ignoreAbort:true,
      reply:arm === 'missing' ? missingReply : foundReply});
    const lookupStart = f.requests.length;
    link.onclick({stopPropagation(){}});
    await f.observe(() => held(f, 'u41-archived-child'), 'The archived child link reached its held archive lookup');
    f.advance(5);
    await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
    const chosen = capture(f), notice = f.el('sessions-notice').textContent;
    f.wire.release('u41-archived-child', arm === 'rejected' ? {status:503,
      reply:{schemaVersion:1, backend:'history', status:'unavailable',
        error:'Fixture archive read failed'}} : undefined);
    await f.pump(40);
    const lookup = f.requests.slice(lookupStart).find(request =>
      request.path === '/api/history/sessions' && request.query.keys === childKey);
    assert.equal(lookup?.status, arm === 'rejected' ? 503 : 200, 'the late lookup was delivered');
    sameMountedView(f, chosen);
    assert.equal(f.api.state.session.sessionRef, f.peer.descriptor.sessionRef);
    assert.equal(f.api.identityOf(f.api.state.session), 'native:windows-history:' + f.peer.descriptor.uuid);
    assert.equal(f.counts.open, chosen.counts.open);
    assert.equal(f.counts.close, chosen.counts.close);
    assert.equal(f.el('sessions-notice').textContent, notice, 'a superseded archive lookup publishes no notice');
    assert.doesNotMatch(f.el('sessions-notice').textContent, /not in 📦 History|Cannot open that archived conversation/);
    noTargetSince(f, chosen.messageAt);
    assert.equal(f.requests.slice(chosen.requestAt).some(request => request.path === '/api/history/events' &&
      request.query.key === childKey), false, 'the late lookup never opens the archived child');
  });
  await t.test('current child control', async child => {
    const f = await archivedFixture(child);
    const link = childLinkOf(f);
    f.wire.plan({id:'u41-archived-current', path:'/api/history/sessions',
      match:request => request.query.keys === childKey, hold:true, ignoreAbort:true, reply:foundReply});
    const start = f.requests.length, messages = f.messages.length;
    link.onclick({stopPropagation(){}});
    await f.observe(() => held(f, 'u41-archived-current'), 'The current child click reached its held archive lookup');
    f.wire.release('u41-archived-current');
    await f.observe(() => f.api.state.session?.key === childKey, 'The current child click opens the archived child');
    await f.pump(20);
    assert.equal(f.api.state.session.backend, 'history');
    assert.equal(f.api.state.session.archivedBackend, 'claude');
    assert.equal(f.api.state.target, null, 'the archived child is never a Send target');
    assert.equal(f.el('history-target').disabled, true);
    noTargetSince(f, messages);
    const reads = f.requests.slice(start);
    assert.ok(reads.some(request => request.path === '/api/history/events' && request.query.key === childKey));
    assert.equal(reads.some(request => ['/api/claude/events', '/api/opencode/events'].includes(request.path)), false,
      'the archived child never opens a live copy');
  });
  await t.test('live OpenCode child press intent', async child => {
    const childId = 'ses_u41child00000001';
    let ocCallSeq = null;
    const f = await fixture(child, {source:'opencode', rows:220, prepare:sample => {
      const holder = [...sample.events].reverse().find(event => event.calls?.length);
      ocCallSeq = holder.seq;
      Object.assign(holder.calls[0], {childSessionId:childId});
    }});
    const row = [...f.api.state.rows.values()].find(candidate =>
      candidate.seq === ocCallSeq && candidate.calls?.some(call => call.child));
    assert.ok(row, 'the live OpenCode call row is mounted with its child link');
    const link = row.calls.find(call => call.child).child;
    assert.match(link.textContent, /↳ Open child conversation · ses_u41child00000001/);
    f.wire.plan({id:'u41-oc-child', path:'/api/opencode/events',
      match:request => request.query.id === childId, hold:true, ignoreAbort:true});
    const childStart = f.requests.length;
    link.onclick({stopPropagation(){}});
    await f.observe(() => held(f, 'u41-oc-child'), 'The live child link reached its held OpenCode read');
    f.advance(5);
    await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
    const chosen = capture(f);
    f.wire.release('u41-oc-child');
    await f.pump(40);
    sameMountedView(f, chosen);
    assert.equal(f.api.state.session.sessionRef, f.peer.descriptor.sessionRef);
    assert.equal(f.api.identityOf(f.api.state.session), 'native:windows-history:' + f.peer.descriptor.uuid);
    noTargetSince(f, chosen.messageAt);
    assert.ok(f.requests.slice(childStart).some(request =>
      request.path === '/api/opencode/events' && request.query.id === childId),
    'the live child branch issued its exact OpenCode read under the press');
  });
});

test('U41 P6 · CV-285 star Show opens a live-only conversation while Programs shows History', async t => {
  for (const backend of ['claude', 'opencode']) await t.test(backend, async child => {
    const f = await fixture(child, {source:backend === 'opencode' ? 'opencode' : 'host-stored',
      rows:220, itemStars:true,
      transport:record => record.path === '/api/history/programs'
        ? new Response(JSON.stringify({schemaVersion:1, backend:'history', status:'empty', units:[],
          claude:[], opencode:[], hasMore:false}))
        : undefined});
    const event = f.data.events.find(candidate => candidate.seq === 11);
    assert.ok(event?.star, 'the live fixture row carries its exact star');
    await f.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
    const storage = H.makeStorage({pane_draft_v1:'  Full unsent desktop words 雪  ',
      pane_originals_v1:'The full original stays with the selected Manager.'});
    f.doc.defaultView.localStorage = storage;
    await f.api.setView('history');
    assert.ok(f.api.state.archive, 'Programs now shows 📦 History');
    assert.equal(f.api.state.view, 'history');
    const beforeStorage = storage.snapshot(), beforeMarks = JSON.stringify([...f.wire.marks]),
      beforeEntries = JSON.stringify(f.wire.library.entries), beforeMutations = f.wire.mutations.length;
    const start = f.requests.length, messages = f.messages.length;
    const identity = backend === 'opencode' ? 'opencode:' + f.sample.descriptor.sessionRef
      : 'host:' + f.sample.descriptor.executionId;
    assert.equal(await f.api.showStar(event.star.key, {label:{program:'SAVE01', title:'Saved live item'}}), true);
    assert.equal(f.api.identityOf(f.api.state.session), identity);
    assert.equal(f.api.state.viewOnly, identity, 'the live Show stays view-only');
    assert.equal(f.api.state.targetAction, null, 'the read-only Show starts no Send target action');
    assert.deepEqual(storage.snapshot().entries, beforeStorage.entries);
    assert.equal(JSON.stringify([...f.wire.marks]), beforeMarks);
    assert.equal(JSON.stringify(f.wire.library.entries), beforeEntries);
    assert.equal(f.wire.mutations.length, beforeMutations);
    assert.ok(f.api.state.archive, 'Programs still shows 📦 History');
    assert.equal(f.api.state.view, 'history');
    assert.equal(f.api.state.inventory.length, 0, 'Show never returns Programs to its live inventory');
    assert.equal(f.api.state.oc.rows.length, 0);
    const reads = f.requests.slice(start);
    assert.equal(reads.some(request =>
      ['/api/claude/sessions', '/api/opencode/programs', '/api/history/programs'].includes(request.path)), false,
      'Show never changes the Programs source');
    noTargetSince(f, messages);
    const flashed = [...f.api.state.rows.values()].filter(row => row.node.classList.contains('reveal-flash'));
    assert.equal(flashed.length, 1, 'only the exact starred row flashes');
    assert.equal(flashed[0].seq, event.seq);
    if (backend === 'opencode') {
      assert.ok(reads.some(request => request.path === '/api/opencode/events' &&
        request.query.id === f.sample.descriptor.sessionRef));
    } else {
      assert.ok(reads.some(request => request.path === '/api/conversation/binding' &&
        request.query.projection === 'host' &&
        request.query.sessionKey === 'claude:cc-' + f.sample.descriptor.uuid));
      assert.ok(reads.some(request => request.path === '/api/claude/events'));
    }
  });
});
