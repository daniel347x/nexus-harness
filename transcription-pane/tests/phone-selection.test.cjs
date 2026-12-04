// U23 P9–P11: the phone's one owner of choice, descriptor and view intent, offline.
// The REAL phone shell runs in a Node VM (only its automatic start is removed); the real
// conversation-reader and item-stars clients answer over an inert route family. The conditional
// conversation-selection.js bootstrap lives in u23-phone-fixture.cjs (T12: its exact bytes when
// the asset exists, the unchanged base shell when it does not). No live pane, OpenCode, host,
// provider, credentials, browser or production port is touched here.
//
// U23-P9  · the phone owner: synchronous chip binding, every Show read-only, the latest press wins.
// U23-P10 · descriptors and D1 from recorded role facts on every phone route.
// U23-P11 · Programs Read › and a genuine OpenCode promotion never choose a Manager (isolated
//           by design: contract questions Q1–Q3 may still strike this policy).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { Storage, UUID, OC_ID, phoneServer, phoneRules } = require('./u23-phone-fixture.cjs');
const {streamResponse, messageEvents} = require('./pane-fixture.cjs');

const SEARCH_MANAGER = 'Manager-Session-';

// ---- U23-P9 ------------------------------------------------------------------------------------

test('U23-P9 · a real chip choice binds its target and revision before the held chat and state reads', async () => {
  const server = phoneServer();
  const a = server.addClaude({ uuid: UUID(61), title: SEARCH_MANAGER + '401' });
  const b = server.addClaude({ uuid: UUID(62), title: SEARCH_MANAGER + '402' });
  const f = phoneRules(server);
  f.api.state.managers = [a, b];

  const chatGate = server.hold('/api/claude/events');
  const stateGate = server.hold('/api/claude/state');
  const before = f.api.state.selectionRevision;
  const opening = f.api.selectManager(a.executionId);

  // The press's own task: the chip's identity, its target and exactly one revision are bound
  // before either read is allowed to answer. Dan's next tap can therefore never race a slow read.
  assert.equal(f.api.state.selected, a.executionId, 'the chip identity is bound synchronously');
  assert.equal(f.api.state.target.executionId, a.executionId, 'its target is bound synchronously');
  assert.equal(f.api.state.target.backend, 'claude');
  assert.equal(f.api.state.selectionRevision, before + 1, 'exactly one revision per choice');
  assert.equal(f.api.state.selectionEpoch > 0, true, 'the cross-tab epoch is written with the choice');
  assert.equal(f.storage.getItem('pane_m_v1:target'), a.executionId, 'the selected target is written before the reads');
  assert.equal(f.api.state.chat.executionId, a.executionId, 'its fresh chat is the one on screen');
  chatGate.release();
  stateGate.release();
  await opening;

  assert.equal(f.api.state.selectionRevision, before + 1, 'the choice settles on the same one revision');
  assert.equal(f.api.state.selected, a.executionId);
  assert.equal(f.api.state.target.executionId, a.executionId);

  // The owner the plan builds in phoneManager: its factory is the module's, not a phone copy.
  assert.equal(typeof f.ctx.opcConversationSelection?.createConversationSelection, 'function',
    'phoneManager builds the one conversation-selection owner');
});

test('U23-P9 · every Show is read-only, with or without the old readOnly flag', async () => {
  const server = phoneServer();
  const a = server.addClaude({ uuid: UUID(63), title: SEARCH_MANAGER + '403' });
  const b = server.addClaude({ uuid: UUID(64), title: SEARCH_MANAGER + '404' });
  const c = server.addClaude({ uuid: UUID(65), title: SEARCH_MANAGER + '405' });
  const f = phoneRules(server);
  f.api.state.managers = [a, b, c];
  await f.api.selectManager(a.executionId);
  f.el('draft').value = '  the phone draft words Ω  ';
  f.storage.setItem('pane_m_v1:original', '  the exact original receipt  ');
  const revision = f.api.state.selectionRevision;

  // (a) A conversation Show naming a listed Manager, with no readOnly flag: it may be viewed,
  // never chosen. The base's phoneShowTurn passes readOnly:false through to phoneOpenSession,
  // whose listed-Manager branch selects.
  const cDescriptor = {
    backend: 'claude', sessionRef: c.sessionRef, scopeRef: c.scopes[0].scopeRef, executionId: c.executionId,
    uuid: c.uuid, source: 'host', title: c.title, label: 'Manager', role: 'Manager', displayRole: 'manager', roleSource: 'host',
  };
  assert.equal(await f.api.showTurn({ session: { kind: 'viewer', descriptor: cDescriptor }, seq: 1 }), true);
  assert.equal(f.api.state.selected, a.executionId, 'a conversation Show never chooses its Manager');
  assert.equal(f.api.state.target.executionId, a.executionId, 'the Send target stays A');
  assert.equal(f.api.state.selectionRevision, revision, 'a Show takes no selection revision');
  assert.equal(f.api.state.viewing?.executionId, c.executionId, 'C is the read-only conversation on screen');
  assert.equal(f.el('draft').value, '  the phone draft words Ω  ');
  assert.equal(f.storage.getItem('pane_m_v1:original'), '  the exact original receipt  ');
  assert.equal(f.storage.getItem('pane_m_v1:target'), a.executionId);

  // (b) A Manager turn with no readOnly flag: still read-only.
  const bManager = { kind: 'manager', executionId: b.executionId, opencodeSessionId: null, title: b.title, label: 'Manager' };
  assert.equal(await f.api.showTurn({ session: bManager, seq: 1 }), true);
  assert.equal(f.api.state.selected, a.executionId, 'a Manager Show never selects it');
  assert.equal(f.api.state.target.executionId, a.executionId);
  assert.equal(f.api.state.viewing?.executionId, b.executionId, 'B is viewed read-only');
  assert.equal(f.el('draft').value, '  the phone draft words Ω  ');

  // (c) Preserved control: showing the already-selected Manager only leaves the viewer.
  assert.equal(await f.api.showTurn({ session: { ...bManager, executionId: a.executionId, title: a.title }, seq: 1 }), true);
  assert.equal(f.api.state.viewing, null, 'the selected Manager comes back as it was left');
  assert.equal(f.api.state.selected, a.executionId);
  assert.equal(f.el('draft').value, '  the phone draft words Ω  ');

  // (d) A later Manager Show again lands read-only, never on the composer.
  assert.equal(await f.api.showTurn({ session: bManager, seq: 1 }), true);
  assert.equal(f.api.state.selected, a.executionId);
  assert.equal(f.api.state.viewing?.executionId, b.executionId);
  assert.equal(f.storage.getItem('pane_m_v1:original'), '  the exact original receipt  ');
});

test('U23-P9 · a late page cannot flash the newer choice and a stale pressedAt is superseded', async () => {
  const server = phoneServer();
  const a = server.addClaude({ uuid: UUID(66), title: SEARCH_MANAGER + '406' });
  const b = server.addClaude({
    uuid: UUID(67), title: SEARCH_MANAGER + '407',
    events: [{ seq: 50, kind: 'assistant', uuid: 'b-row-50', recordRef: 'b-rec-50', text: 'B answer fifty', time: 5, calls: [], partial: false, scope: 'main' }],
  });
  const v = server.addClaude({
    uuid: UUID(68), source: 'native', executionId: null, title: 'A read conversation',
    events: [
      { seq: 60, kind: 'user', uuid: 'v-row-0', recordRef: 'v-rec-0', text: 'V question', time: 1, calls: [], partial: false, scope: 'main' },
      { seq: 61, kind: 'assistant', uuid: 'v-row-1', recordRef: 'v-rec-1', text: 'V answer', time: 2, calls: [], partial: false, scope: 'main' },
    ],
  });
  const f = phoneRules(server);
  f.api.state.managers = [a, b];
  await f.api.selectManager(a.executionId);

  const vDescriptor = { backend: 'claude', sessionRef: v.sessionRef, scopeRef: v.scopes[0].scopeRef, uuid: v.uuid, source: 'native', title: v.title, label: 'Session' };
  await f.api.openSession({ type: 'open-session', schemaVersion: 1, session: vDescriptor }, { readOnly: true });
  await f.until(() => f.api.state.viewing?.chat?.rows?.size === 2, 'the read-only conversation’s first page');

  // A Show of a turn this conversation has not loaded: its page is held, then B is chosen.
  const gate = server.hold('sessionRef=' + v.sessionRef);
  const late = f.api.showTurn({ session: { kind: 'viewer', descriptor: vDescriptor }, seq: 50 });
  await f.until(() => gate.matched, 'the held Show page');
  await f.api.selectManager(b.executionId);
  const bChat = f.api.state.chat;
  const bRow = [...bChat.rows.values()].find(row => row.event.seq === 50);
  assert.ok(bRow, 'B’s own conversation holds the row at the stale turn’s position');
  bRow.node._top = 5000;

  // The older Show's page now answers, after the newer choice.
  gate.release();
  const landed = await late;
  assert.equal(landed, false, 'a Show superseded by a newer press lands nothing');
  assert.equal(f.api.state.selected, b.executionId);
  assert.equal(bRow.node.classList.contains('m-flash'), false, 'the late page never flashes the newer conversation’s row');

  // A turn stamped before the page's latest press is superseded without taking the intent.
  const stalePressedAt = Date.now() - 60000;
  const before = { selected: f.api.state.selected, viewing: f.api.state.viewing, revision: f.api.state.selectionRevision };
  assert.equal(await f.api.showTurn({
    session: { kind: 'manager', executionId: a.executionId, opencodeSessionId: null, title: a.title, label: 'Manager' },
    seq: 1, pressedAt: stalePressedAt,
  }), false);
  assert.equal(f.api.state.selected, before.selected);
  assert.equal(f.api.state.viewing, before.viewing);
  assert.equal(f.api.state.selectionRevision, before.revision);
});

test('U23-P9 · two pages and a re-created page each own their press', async () => {
  const server = phoneServer();
  const a = server.addClaude({ uuid: UUID(69), title: SEARCH_MANAGER + '409' });
  const b = server.addClaude({ uuid: UUID(70), title: SEARCH_MANAGER + '410' });
  const f = phoneRules(server);
  f.api.state.managers = [a, b];
  await f.api.selectManager(a.executionId);
  const fState = { selected: f.api.state.selected, revision: f.api.state.selectionRevision, viewing: f.api.state.viewing };

  // A second phone page has its own owner, clock and press; a stamp from before this page's own
  // press is not a reason to drop this page's Show.
  const g = phoneRules(server, { storage: f.storage });
  g.api.state.managers = [a, b];
  const stale = Date.now() - 60000;
  assert.equal(await g.api.showTurn({
    session: { kind: 'manager', executionId: b.executionId, opencodeSessionId: null, title: b.title, label: 'Manager' },
    seq: 1, pressedAt: stale,
  }), true);
  assert.equal(g.api.state.selected, null, 'the second page chooses nothing by itself');
  assert.equal(g.api.state.viewing?.executionId, b.executionId);
  assert.equal(g.api.state.selectionRevision, 0);
  assert.equal(f.api.state.selected, fState.selected, 'the first page’s choice is untouched by the second');

  // A re-created page from the same storage behaves as the first: its own chip press, then a
  // read-only Show that keeps that choice.
  const h = phoneRules(server, { storage: new Storage(f.storage) });
  h.api.state.managers = [a, b];
  await h.api.selectManager(a.executionId);
  assert.equal(await h.api.showTurn({
    session: { kind: 'manager', executionId: b.executionId, opencodeSessionId: null, title: b.title, label: 'Manager' }, seq: 1,
  }), true);
  assert.equal(h.api.state.selected, a.executionId, 'the re-created page keeps its own chip choice');
  assert.equal(h.api.state.viewing?.executionId, b.executionId);
  assert.equal(f.api.state.selected, fState.selected);
  assert.equal(f.api.state.selectionRevision, fState.revision);
});

test('U23-P9 · read-only browsing keeps an actual background Refine then Send on A', async () => {
  const server = phoneServer();
  const a = server.addClaude({uuid:UUID(90), title:'Manager-Session-430'});
  const b = server.addClaude({uuid:UUID(91), title:'Manager-Session-431'});
  let releaseProvider, providerAsked = false;
  const provider = new Promise(resolve => { releaseProvider = resolve; });
  const ordinary = server.handle;
  server.handle = async (url, options = {}) => {
    if (String(url) === 'https://api.anthropic.com/v1/messages') {
      providerAsked = true;
      return provider;
    }
    return ordinary(url, options);
  };
  const f = phoneRules(server, {refine:true, drafts:true});
  f.api.state.managers = [a, b];
  await f.api.selectManager(a.executionId);
  f.storage.setItem('refine_anthropic_api_key', 'offline-not-a-key');
  // This is the product's existing explicit no-context mode, not a special
  // Refine implementation or a synthetic background-job state.
  f.storage.setItem('pane_m_v1:no_context', 'true');
  const raw = '  The complete dictated words before Refine Ω  ';
  const c = f.ctx.opcComposer.get();
  const view = f.ctx.opcComposerView.mount({composer:c, box:'main', textarea:f.el('draft'), document:f.doc});
  f.el('draft').value = raw;
  f.el('draft').dispatchEvent(new Event('input'));
  const draftId = c.state().shown.main;
  const running = f.api.refineSend();
  await f.until(() => providerAsked, 'The real RA&S owner reached its held provider');
  const shownAfterQueue = c.state().shown.main;
  const revision = f.api.state.selectionRevision;
  await f.api.openSession({type:'open-session', schemaVersion:1, session:{
    backend:'claude', sessionRef:b.sessionRef, scopeRef:b.scopes[0].scopeRef,
    source:'host', executionId:b.executionId, uuid:b.uuid, title:b.title,
    role:'Manager', roleSource:'host',
  }}, {readOnly:true});
  assert.equal(f.api.state.selected, a.executionId);
  assert.equal(f.api.state.target.executionId, a.executionId);
  assert.equal(f.api.state.selectionRevision, revision);
  assert.equal(c.state().shown.main, shownAfterQueue, 'browsing keeps the pill shown after RA&S queued');
  assert.equal(c.state().pills[draftId].text, raw);
  assert.equal(c.state().pills[draftId].phase, 'waiting');
  assert.equal(f.el('draft').value, '');
  assert.equal(f.el('draft').readOnly, false);
  const saved = JSON.parse(f.storage.getItem(f.ctx.opcComposer.KEY)).snapshot;
  const heldPill = saved.pills.find(pill => pill.id === draftId);
  assert.equal(heldPill.text, raw, 'the one snapshot keeps the exact words before delivery');
  assert.equal(heldPill.to.executionId, a.executionId, 'the one snapshot keeps the captured destination');
  releaseProvider(streamResponse(messageEvents({stop_reason:'end_turn',
    content:[{type:'text', text:'The complete refined response Ω'}]})));
  await running;
  await c.settled();
  const posts = server.requests.filter(request =>
    request.url === '/api/claude/send' && request.method === 'POST');
  assert.equal(posts.length, 1, 'Only the ordinary RA&S continuation attempts its Send');
  assert.equal(posts[0].body.executionId, a.executionId,
    'The background continuation still sends to its original Manager, not viewed B');
  assert.equal(f.api.state.selected, a.executionId);
  assert.equal(c.state().pills[draftId].phase, 'failed', 'the existing fixture refusal is not an acknowledgement');
  assert.equal(c.state().pills[draftId].text, 'The complete refined response Ω', 'a failed Send keeps its words');
  assert.equal(c.state().pills[draftId].sendId, posts[0].body.messageUuid, 'a failed Send keeps its retained id');
  assert.equal(c.state().pills[draftId].to.executionId, a.executionId, 'a failed Send keeps its captured destination');
  assert.equal(c.state().shown.main, shownAfterQueue, 'the unrelated shown pill survives that refusal');
  assert.ok(c.state().pills[shownAfterQueue], 'the new writing pill stays usable');
  view.destroy();
});

// ---- U23-P10 -----------------------------------------------------------------------------------

test('U23-P10 · selected-target D1 reads the recorded role, not the target or a Manager-looking title', async () => {
  const server = phoneServer();
  const a = server.addClaude({ uuid: UUID(71), title: SEARCH_MANAGER + '411' });
  const x = server.addOpenCode({ title: SEARCH_MANAGER + '412-e' });
  const f = phoneRules(server);
  f.api.state.managers = [a, x];

  // Real inventory rows: a host Claude Manager and a genuine OpenCode Manager both record it.
  await f.api.selectManager(a.executionId);
  assert.equal(f.api.rules.managerChat(), true, 'a recorded host Manager is D1');
  await f.api.selectManager(x.id);
  assert.equal(f.api.state.target.role, 'Manager', 'bindOpenCode spreads the row’s recorded role');
  assert.equal(f.api.state.target.kind, 'manager');
  assert.equal(f.api.rules.managerChat(), true, 'a genuine OpenCode Manager is D1');

  // A target with no recorded role is truthfully not a Manager, however it is titled.
  f.api.state.viewing = null;
  f.api.state.target = { backend: 'claude', executionId: 'cc-00000000-0000-4000-8000-00000000ffff', title: SEARCH_MANAGER + '999', sessionLabel: 'Manager' };
  assert.equal(f.api.rules.managerChat(), false, 'the selected target is not a Manager merely by being the target');
  assert.equal(f.api.rules.recordedManager(f.api.state.target), false);

  // Role precedence: the recorded role wins over a stale display-role.
  f.api.state.viewing = { backend: 'claude', sessionRef: 's-1', scopeRef: 'm-1', role: 'worker', displayRole: 'manager', title: SEARCH_MANAGER + '413' };
  assert.equal(f.api.rules.recordedManager(f.api.state.viewing), false, 'a recorded worker is not a Manager, whatever displayRole says');
  assert.equal(f.api.rules.managerChat(), false);

  // A Manager-looking title with no recorded role stays non-Manager (preserved).
  f.api.state.viewing = { backend: 'claude', sessionRef: 's-2', scopeRef: 'm-2', title: SEARCH_MANAGER + '500', label: 'Manager', sessionLabel: 'Manager' };
  assert.equal(f.api.rules.managerChat(), false, 'a title or label is not a role fact');

  // And a recorded role still reads as D1.
  f.api.state.viewing = { backend: 'claude', sessionRef: 's-3', scopeRef: 'm-3', role: 'Manager', roleSource: 'host', title: SEARCH_MANAGER + '500' };
  assert.equal(f.api.rules.managerChat(), true);
});

test('U23-P10 · a live Claude star opens by the exact binding, carrying recorded role and program with no list', async () => {
  const server = phoneServer();
  const a = server.addClaude({ uuid: UUID(72), title: SEARCH_MANAGER + '414' });
  const uuid = UUID(73);
  const key = 'item:claude:cc-' + uuid + '@msg-9';
  const live = server.addClaude({
    uuid, source: 'host', title: 'Unlisted Manager', listed: false,
    events: [{ seq: 5, kind: 'assistant', uuid: 'unlisted-5', recordRef: 'unlisted-rec-5', text: 'The unlisted answer', time: 5, calls: [], partial: false, scope: 'main', star: { key, ref: 'ref-5' } }],
  });
  server.binding('host', 'claude:cc-' + uuid, {
    role: 'Manager', provenance: 'host', program: 'ABC123', title: 'Unlisted Manager', label: 'Manager',
    binding: { sessionRef: live.sessionRef, scopeRef: live.scopes[0].scopeRef, executionId: live.executionId, generation: 1, fileEpoch: server.entryOf('claude', live.sessionRef).page.fileEpoch },
  });
  server.addStar(key, {
    session: 'claude:cc-' + uuid, seq: 5,
    live: { backend: 'claude', executionId: 'cc-' + uuid, uuid, agentId: null, verified: false },
  });
  // At the base the Show walks the inventory; this inert list is unavailable, so the base open fails.
  server.fail('/api/claude/sessions');

  const f = phoneRules(server, { itemStars: true });
  f.api.state.managers = [a];
  await f.api.selectManager(a.executionId);
  f.el('draft').value = '  my draft, untouched  ';
  f.storage.setItem('pane_m_v1:original', '  original receipt, untouched  ');

  const opened = await f.api.showItem(key, { label: { title: 'Unlisted Manager', role: 'Manager', program: 'ZZZZZZ' } });
  assert.equal(opened, true, 'the exact binding opens the live conversation');
  assert.equal(f.api.state.viewing?.backend, 'claude');
  assert.equal(f.api.state.viewing?.sessionRef, live.sessionRef);
  assert.equal(f.api.state.viewing?.executionId, live.executionId);
  assert.equal(f.api.state.viewing?.role, 'Manager', 'the server’s recorded role is carried');
  assert.equal(f.api.state.viewing?.roleSource, 'host', 'and its provenance');
  assert.equal(f.api.state.viewing?.program, 'ABC123', 'the recorded program wins over the star’s saved fallback');
  assert.equal(f.api.rules.managerChat(), true, 'the shown conversation is D1');
  assert.equal(f.api.state.selected, a.executionId, 'the star never selects a Manager');
  assert.equal(f.api.state.target.executionId, a.executionId, 'the Send target stays A');
  assert.equal(f.el('draft').value, '  my draft, untouched  ');
  assert.equal(f.storage.getItem('pane_m_v1:original'), '  original receipt, untouched  ');
  assert.equal(server.called('/api/claude/sessions'), false, 'a Show re-acquires exactly, never by the inventory list');
  assert.equal(server.bindingCalls.length, 1);
  assert.equal(server.bindingCalls[0].projection, 'host');
  assert.equal(server.bindingCalls[0].sessionKey, 'claude:cc-' + uuid);
});

test('U23-P10 · an unknown resident role refreshes once by the binding after the view is shown', async () => {
  const server = phoneServer();
  const uuid = UUID(74);
  const viewer = server.addClaude({
    uuid, source: 'host', title: 'A conversation', role: 'Manager', displayRole: 'manager', roleSource: 'host',
    events: [{ seq: 0, kind: 'user', uuid: 'r0', recordRef: 'rr0', text: 'Ask', time: 1, calls: [], partial: false, scope: 'main' }],
  });
  server.binding('host', 'claude:cc-' + uuid, {
    role: 'Manager', provenance: 'host', program: 'ABC456', title: 'A conversation', label: 'Manager',
    binding: { sessionRef: viewer.sessionRef, scopeRef: viewer.scopes[0].scopeRef, executionId:viewer.executionId, generation:1, fileEpoch: server.entryOf('claude', viewer.sessionRef).page.fileEpoch },
  });
  const f = phoneRules(server);

  const message = { type: 'open-session', schemaVersion: 1, session: { backend: 'claude', sessionRef: viewer.sessionRef, scopeRef: viewer.scopes[0].scopeRef, uuid, source: 'host', executionId:viewer.executionId, title: 'A conversation', label: 'Session' } };
  const gate = server.hold('/api/conversation/binding');
  const opening = f.api.openSession(message, { readOnly: true });

  // The view is shown first: the descriptor read is not an opening gate.
  assert.equal(f.api.state.viewing?.sessionRef, viewer.sessionRef, 'the conversation is on screen while the binding is still unread');
  assert.equal(f.api.state.viewing?.chat?.reader?.backend, 'claude');
  await f.settle();
  assert.equal(server.called('/api/conversation/binding'), true, 'an unknown resident role asks the exact binding');
  assert.equal(f.api.rules.managerChat(), false, 'no Manager role is invented before the binding answers');
  gate.release();
  await opening;

  assert.equal(server.count('/api/conversation/binding'), 1, 'exactly one refresh, never one per phase');
  assert.equal(f.api.state.viewing?.role, 'Manager');
  assert.equal(f.api.state.viewing?.roleSource, 'host');
  assert.equal(f.api.state.viewing?.program, 'ABC456');
  assert.equal(f.api.rules.managerChat(), true);
  assert.equal(server.bindingCalls[0].projection, 'host');

  // A resident role already recorded needs no refresh at all.
  const known = server.addClaude({
    uuid: UUID(75), source: 'native', executionId: null, title: 'Known conversation', role: 'Manager', roleSource: 'host', displayRole: 'manager',
    events: [{ seq: 0, kind: 'user', uuid: 'k0', recordRef: 'kr0', text: 'Ask', time: 1, calls: [], partial: false, scope: 'main' }],
  });
  await f.api.openSession({ type: 'open-session', schemaVersion: 1, session: { backend: 'claude', sessionRef: known.sessionRef, scopeRef: known.scopes[0].scopeRef, uuid: known.uuid, source: 'native', title: 'Known conversation', label: 'Session', role: 'Manager', roleSource: 'host' } }, { readOnly: true });
  assert.equal(server.count('/api/conversation/binding'), 1, 'a recorded role needs no binding read');
});

test('U23-P10 · a History Show keeps its recorded role and program', async () => {
  const server = phoneServer();
  const a = server.addClaude({ uuid: UUID(76), title: SEARCH_MANAGER + '416' });
  const uuid = UUID(77);
  const session = 'claude:cc-' + uuid;
  const key = 'item:' + session + '@msg-h';
  const archived = server.addHistory({
    key: session, title: 'Archived Manager', role: 'Manager', roleSource: 'history', program: 'HIST01',
    events: [{ seq: 2, kind: 'assistant', uuid: 'h-row-2', recordRef: 'h-rec-2', text: 'The archived answer', time: 2, calls: [], partial: false, scope: 'main', star: { key, ref: 'h-ref' } }],
  });
  server.addStar(key, {
    session, seq: 2,
    history: { key: session, sessionRef: archived.sessionRef, scopeRef: archived.scopeRef, title: 'Archived Manager', program: 'HIST01', role: 'Manager', roleSource: 'history', archivedBackend: 'claude' },
  });
  const f = phoneRules(server, { itemStars: true });
  f.api.state.managers = [a];
  await f.api.selectManager(a.executionId);

  const opened = await f.api.showItem(key, { label: { title: 'Archived Manager', role: 'Manager' } });
  assert.equal(opened, true, 'the archived conversation opens read-only');
  assert.equal(f.api.state.viewing?.backend, 'history');
  assert.equal(f.api.state.viewing?.key, session);
  assert.equal(f.api.state.viewing?.role, 'Manager', 'the recorded role rides the History descriptor');
  assert.equal(f.api.state.viewing?.program, 'HIST01', 'the recorded program rides it too');
  assert.equal(f.api.rules.managerChat(), true);
  assert.equal(f.api.state.selected, a.executionId, 'a History Show never chooses a Manager');
  assert.equal(f.api.state.target.executionId, a.executionId);
});

test('U23-P10 · OpenCode and native bindings stay truthfully unknown and non-Manager', async () => {
  const server = phoneServer();
  const a = server.addClaude({ uuid: UUID(78), title: SEARCH_MANAGER + '418' });
  const ocId = OC_ID('live');
  const ocKey = 'item:opencode:' + ocId + '@msg-live';
  server.addOpenCode({
    id: ocId, listed: false, title: 'An unlisted OpenCode conversation', role: 'worker', kind: 'worker',
    events: [{ seq: 1, kind: 'assistant', uuid: 'oc-live-1', recordRef: 'oc-live-r1', text: 'OpenCode live answer', time: 2, calls: [], partial: false, scope: 'main', star: { key: ocKey, ref: 'oc-ref' } }],
  });
  // The pinned base's /api/conversation/binding answers these projections truthfully unknown (Q10).
  server.binding('opencode', 'opencode:' + ocId, {
    role: 'unknown', provenance: 'opencode', program: null, title: 'An unlisted OpenCode conversation',
    binding: { sessionRef: ocId, scopeRef: 'main', executionId: null, generation: null },
  });
  server.addStar(ocKey, { session: 'opencode:' + ocId, seq: 1, live: { backend: 'opencode', id: ocId } });

  const uuid = UUID(79);
  const nativeKey = 'item:claude:cc-' + uuid + '@msg-n';
  const native = server.addClaude({
    uuid, source: 'native', executionId: null, listed: false, title: 'A native conversation', role: null, displayRole: null, roleSource: null,
    events: [{ seq: 3, kind: 'assistant', uuid: 'native-3', recordRef: 'native-r3', text: 'Native answer', time: 3, calls: [], partial: false, scope: 'main', star: { key: nativeKey, ref: 'native-ref' } }],
  });
  server.binding('native', 'claude:cc-' + uuid, {
    role: 'unknown', provenance: 'native', program: null, title: 'A native conversation',
    binding: { sessionRef: native.sessionRef, scopeRef: native.scopes[0].scopeRef, executionId: null, generation: null },
  });
  server.addStar(nativeKey, { session: 'claude:cc-' + uuid, seq: 3, live: { backend: 'claude', uuid, agentId: null, verified: false } });

  const f = phoneRules(server, { itemStars: true });
  f.api.state.managers = [a];
  await f.api.selectManager(a.executionId);
  f.el('draft').value = '  untouched while reading  ';

  const ocOpened = await f.api.showItem(ocKey, { label: { title: 'An unlisted OpenCode conversation', role: 'worker', program: 'SAVE02' } });
  await f.settle();
  assert.equal(ocOpened, true, 'the OpenCode conversation is readable');
  assert.equal(f.api.state.viewing?.backend, 'opencode');
  assert.equal(f.api.state.viewing?.role, 'unknown', 'the binding said unknown and nothing improves on it');
  assert.equal(f.api.state.viewing?.program, 'SAVE02', 'the star’s saved program is the only program there is');
  assert.equal(f.api.rules.managerChat(), false, 'unknown stays non-Manager on OpenCode');
  assert.equal(f.api.state.managers.some(row => f.api.rules.mid(row) === ocId), false, 'an unlisted non-Manager never becomes a chip');
  assert.equal(f.api.state.selected, a.executionId);

  const nativeOpened = await f.api.showItem(nativeKey, { label: { title: 'A native conversation', role: 'Session', program: 'SAVE03' } });
  await f.settle();
  assert.equal(nativeOpened, true, 'the native conversation is readable');
  assert.equal(f.api.state.viewing?.backend, 'claude');
  assert.equal(f.api.state.viewing?.sessionRef, native.sessionRef);
  assert.equal(f.api.state.viewing?.roleSource ?? null, null,
    'Canonical unknown role facts keep null provenance, as P1 specifies');
  assert.equal(f.api.state.viewing?.program, 'SAVE03');
  assert.equal(f.api.rules.managerChat(), false, 'unknown stays non-Manager on a native binding');
  assert.equal(f.api.state.selected, a.executionId, 'neither read changed the Send target');
  assert.equal(f.el('draft').value, '  untouched while reading  ');
  assert.ok(server.count('/api/conversation/binding') >= 2, 'each live projection is re-acquired by its exact binding');
  assert.deepEqual([...new Set(server.bindingCalls.map(call => call.projection))], ['opencode', 'native'],
    'one exact binding read per live projection, never an inventory walk');
});

test('U23-P10 · a held ★ discovery cannot reopen its conversation after a newer chip press', async t => {
  const key = 'item:claude:cc-' + UUID(503) + '@finder';
  const server = phoneServer();
  const a = server.addClaude({uuid:UUID(503), events:[
    {seq:1, kind:'assistant', uuid:'finder-A-1', recordRef:'finder-A-rec-1',
      text:'A saved reply', time:1, calls:[], partial:false, scope:'main',
      star:{key, ref:'finder-ref'}},
  ]});
  const b = server.addClaude({uuid:UUID(504)});
  server.addStar(key, {live:{backend:'claude', uuid:a.uuid, executionId:a.executionId}, seq:1});
  const f = phoneRules(server, {itemStars:true});
  f.api.state.managers = [a, b];
  await f.api.selectManager(b.executionId);
  const gate = server.hold('/api/item-stars/resolve');
  const old = f.api.showItem(key, {label:{title:'A saved reply'}});
  await f.until(() => gate.matched, 'The old Show is held at discovery');
  await f.api.selectManager(b.executionId);
  f.el('draft').value = 'These words still go to B.';
  gate.release();
  const landed = await old;
  const shown = f.api.state.viewing?.chat || f.api.state.chat;
  const flashed = [...shown.rows.values()].filter(row => row.node.classList.contains('m-flash'));
  const aReads = server.requests.filter(request => {
    const url = new URL(request.url, 'http://pane.test');
    return url.pathname === '/api/claude/events' && url.searchParams.get('sessionRef') === a.sessionRef;
  });
  t.diagnostic(JSON.stringify({landed, flashed:flashed.length, aReads:aReads.length,
    viewing:f.api.state.viewing?.executionId ?? null, selected:f.api.state.selected}));
  assert.equal(landed, false, 'An older discovery may not begin a fresh Show after the newer press');
  assert.equal(f.api.state.viewing, null);
  assert.equal(aReads.length, 0, 'The superseded discovery never opens A');
  assert.equal(flashed.length, 0, 'The superseded discovery never flashes a row');
  assert.equal(f.api.state.selected, b.executionId);
  assert.equal(f.el('draft').value, 'These words still go to B.');
});

test('U23-P10 · tapping the selected Manager chip from a viewer supersedes a held Show', async t => {
  const server = phoneServer();
  const a = server.addClaude({uuid:UUID(501), events:[
    {seq:99, kind:'assistant', uuid:'A-row-99', recordRef:'A-rec-99',
      text:'A has its own row here.', time:1, calls:[], partial:false, scope:'main'},
  ]});
  const b = server.addClaude({uuid:UUID(502), events:[
    {seq:120, kind:'user', uuid:'B-row-120', recordRef:'B-rec-120', text:'B question', time:1, calls:[], partial:false, scope:'main'},
    {seq:121, kind:'assistant', uuid:'B-row-121', recordRef:'B-rec-121', text:'B answer', time:2, calls:[], partial:false, scope:'main'},
  ]});
  const f = phoneRules(server);
  f.api.state.managers = [a, b];
  await f.api.selectManager(a.executionId);
  const message = {type:'open-session', schemaVersion:1, session:{
    backend:'claude', source:b.source, sessionRef:b.sessionRef, scopeRef:b.scopes[0].scopeRef,
    executionId:b.executionId, uuid:b.uuid, title:b.title, role:b.role, roleSource:b.roleSource,
  }};
  await f.api.openSession(message, {readOnly:true});
  await f.until(() => f.api.state.viewing?.chat?.rows.size === 2, 'The temporary viewer is loaded');
  const gate = server.hold('sessionRef=' + b.sessionRef);
  const old = f.api.showTurn({session:{kind:'viewer', descriptor:message.session}, seq:99});
  await f.until(() => gate.matched, 'The old viewer Show reached its read');
  await f.api.selectManager(a.executionId);
  const currentRow = [...f.api.state.chat.rows.values()].find(row => row.event.seq === 99);
  assert.ok(currentRow, 'The selected Manager has its own row at the old turn position');
  gate.release();
  const landed = await old, flashed = currentRow.node.classList.contains('m-flash');
  t.diagnostic(JSON.stringify({landed, flashed, selected:f.api.state.selected}));
  assert.equal(landed, false);
  assert.equal(flashed, false, 'The old viewer Show never flashes the selected Manager chat');
  assert.equal(f.api.state.viewing, null);
  assert.equal(f.api.state.selected, a.executionId);
});

test('U23-P10 · a recorded worker role with displayRole manager stays non-Manager', t => {
  const f = phoneRules(phoneServer());
  f.api.state.viewing = {backend:'claude', uuid:UUID(505), role:'worker', displayRole:'manager'};
  t.diagnostic(JSON.stringify({recordedRole:f.api.state.viewing.role,
    displayRole:f.api.state.viewing.displayRole, managerChat:f.api.rules.managerChat()}));
  assert.equal(f.api.rules.managerChat(), false, 'A recorded worker has no Manager read dots');
});

// ---- U23-P11 (its own isolated group: Q1–Q3 may strike this policy) ----------------------------

test('U23-P11 · Programs Read of a listed Manager B leaves A’s Send target and draft', async () => {
  const server = phoneServer();
  const a = server.addClaude({ uuid: UUID(80), title: SEARCH_MANAGER + '420' });
  const b = server.addClaude({ uuid: UUID(81), title: SEARCH_MANAGER + '421' });
  const f = phoneRules(server);
  f.api.state.managers = [a, b];
  await f.api.selectManager(a.executionId);
  f.el('draft').value = '  A’s draft words 雪  ';
  f.storage.setItem('pane_m_v1:original', '  A’s original  ');
  const revision = f.api.state.selectionRevision;
  const messageFor = row => ({
    type: 'open-session', schemaVersion: 1,
    session: { backend: 'claude', sessionRef: row.sessionRef, scopeRef: row.scopes[0].scopeRef, executionId: row.executionId, uuid: row.uuid, source: 'host', title: row.title, label: 'Manager' },
  });

  // Read › on the listed Manager B while A is the selected Manager: B is viewed, never chosen.
  await f.api.openSession(messageFor(b));
  assert.equal(f.api.state.selected, a.executionId, 'Read › of a listed Manager never chooses it');
  assert.equal(f.api.state.target.executionId, a.executionId, 'the composer’s Send target stays A');
  assert.equal(f.api.state.selectionRevision, revision, 'and takes no selection revision');
  assert.equal(f.api.state.viewing?.executionId, b.executionId, 'B is the read-only conversation on screen');
  const chip = f.el('managers').querySelector('.m-viewer');
  assert.ok(chip, 'the viewed conversation has its own chip');
  assert.equal(chip.children[1].textContent, b.title, 'the chip names B');
  assert.equal(f.el('draft').value, '  A’s draft words 雪  ');
  assert.equal(f.storage.getItem('pane_m_v1:original'), '  A’s original  ');
  assert.equal(f.storage.getItem('pane_m_v1:target'), a.executionId);

  // Preserved control: Read › on the already-selected A only leaves the viewer.
  await f.api.openSession(messageFor(a));
  assert.equal(f.api.state.viewing, null, 'reading the selected Manager comes back to it');
  assert.equal(f.api.state.selected, a.executionId);
  assert.equal(f.el('draft').value, '  A’s draft words 雪  ');

  // The Manager stays one chip tap away: the chip still chooses B.
  await f.api.selectManager(b.executionId);
  assert.equal(f.api.state.selected, b.executionId);
  assert.equal(f.storage.getItem('pane_m_v1:target'), b.executionId);
});

test('U23-P11 · a genuine unlisted OpenCode Manager adds its chip without choosing it', async () => {
  const server = phoneServer();
  const a = server.addClaude({ uuid: UUID(82), title: SEARCH_MANAGER + '422' });
  const ocId = OC_ID('promote');
  const live = server.addOpenCode({
    id: ocId, listed: false, title: SEARCH_MANAGER + '423-e',
    events: [{ seq: 0, kind: 'user', uuid: 'p0', recordRef: 'pr0', text: 'OpenCode ask', time: 1, calls: [], partial: false, scope: 'main' }],
  });
  const f = phoneRules(server);
  f.api.state.managers = [a];
  await f.api.selectManager(a.executionId);
  f.el('draft').value = '  A’s words while a viewer validates  ';
  f.storage.setItem('pane_m_v1:original', '  A’s original while a viewer validates  ');
  const revision = f.api.state.selectionRevision;

  // Read › an OpenCode conversation the inventory does not hold; the server's genuine Manager
  // answer adds the chip, and only Dan's own chip tap may choose it.
  await f.api.openSession({ type: 'open-session', schemaVersion: 1, session: { backend: 'opencode', id: ocId, title: live.title, label: 'OpenCode' } });
  await f.until(() => f.api.state.managers.some(row => f.api.rules.mid(row) === ocId), 'the genuine Manager chip');
  assert.equal(f.api.state.selected, a.executionId, 'a genuine promotion never chooses the Manager');
  assert.equal(f.api.state.target.executionId, a.executionId, 'the Send target stays A');
  assert.equal(f.api.state.selectionRevision, revision);
  assert.equal(f.api.state.viewing?.sessionRef, ocId, 'the promoted conversation stays the read-only view');
  assert.equal(f.el('draft').value, '  A’s words while a viewer validates  ');
  assert.equal(f.storage.getItem('pane_m_v1:original'), '  A’s original while a viewer validates  ');
  assert.equal(f.storage.getItem('pane_m_v1:target'), a.executionId);

  // The chip is the way to choose it.
  await f.api.selectManager(ocId);
  assert.equal(f.api.state.selected, ocId);
  assert.equal(f.api.state.viewing, null);
  assert.equal(f.storage.getItem('pane_m_v1:target'), ocId);
});
