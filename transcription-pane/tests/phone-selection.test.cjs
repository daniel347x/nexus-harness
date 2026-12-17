// U23 P9–P11 phone policy, aligned with the rebuilt Destination 2 phone shell (static/m.js).
// The REAL phone shell runs in a Node VM (only its automatic start is removed) over the inert
// phoneServer route family. The retired V1 conversation-reader/viewer cases, cross-panel
// Show supersession, binding-refresh, star-discovery and OpenCode promotion cases were deleted
// with the V1 code paths; the live selection, read-only viewing, background RA&S and recorded
// Manager-role rules remain.
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { UUID, OC_ID, phoneServer, phoneRules } = require('./u23-phone-fixture.cjs');
const { metadataApi } = require('./_app_metadata_fixture.cjs');

const SEARCH_MANAGER = 'Manager-Session-';
const TARGET_KEY = 'pane_m_v1:target';

function jsonReply(data, status = 200) {
  const raw = JSON.stringify(data);
  return { ok: status < 400, status, headers: {}, text: async () => raw, json: async () => JSON.parse(raw) };
}
// Destination 2 keys every Manager row by its Room session id (`cc-...` for host Claude Managers).
function roomRow(row) { row.id = row.executionId; return row; }
function sessionOf(row) {
  return { id: row.id, runtime: row.backend || 'claude', role: 'Manager', is_manager: true,
    display_name: row.title, state: 'open', generation: row.generation || 1, turn_live: false };
}
function routeRoomSessions(f) {
  // Answer GET /api/v2/sessions/<sid> from the fixture's declared rows; everything else stays inert.
  const original = f.ctx.fetch;
  f.ctx.fetch = async (url, options = {}) => {
    const full = String(url);
    if (full.startsWith('/api/v2/sessions/')) {
      const sid = decodeURIComponent(full.slice('/api/v2/sessions/'.length).split(/[?#]/)[0]);
      const row = f.api.state.managers.find(r => (r.id || r.executionId) === sid) || { id: sid, title: 'Manager' };
      return jsonReply({ schemaVersion: 1, session: sessionOf(row) });
    }
    return original(full, options);
  };
}

// ---- U23-P9 ------------------------------------------------------------------------------------

test('U23-P9 · a real chip choice binds its target and revision before the held Room session read', async () => {
  const server = phoneServer();
  const a = roomRow(server.addClaude({ uuid: UUID(61), title: SEARCH_MANAGER + '401' }));
  const b = roomRow(server.addClaude({ uuid: UUID(62), title: SEARCH_MANAGER + '402' }));
  const f = phoneRules(server);
  f.api.state.managers = [a, b];
  routeRoomSessions(f);
  let releaseRoom;
  const held = new Promise(resolve => { releaseRoom = resolve; });
  const original = f.ctx.fetch;
  f.ctx.fetch = async (url, options = {}) => {
    if (String(url).startsWith('/api/v2/sessions/')) {
      await held;
      return jsonReply({ schemaVersion: 1, session: { ...sessionOf(a), generation: 2 } });
    }
    return original(url, options);
  };

  const before = f.api.state.selectionRevision;
  const opening = f.api.selectManager(a.executionId);

  // The press's own task: the chip's identity, its target and exactly one revision are bound
  // before the Room read is allowed to answer.
  assert.equal(f.api.state.selected, a.executionId, 'the chip identity is bound synchronously');
  assert.equal(f.api.state.target.executionId, a.executionId, 'its target is bound synchronously');
  assert.equal(f.api.state.target.backend, 'claude');
  assert.equal(f.api.state.selectionRevision, before + 1, 'exactly one revision per choice');
  assert.equal(f.api.state.selectionEpoch > 0, true, 'the cross-tab epoch is written with the choice');
  assert.equal(f.storage.getItem(TARGET_KEY), a.executionId, 'the selected target is written before the read');
  releaseRoom();
  await opening;

  assert.equal(f.api.state.selectionRevision, before + 1, 'the choice settles on the same one revision');
  assert.equal(f.api.state.selected, a.executionId);
  assert.equal(f.api.state.target.id, a.executionId);
  assert.equal(f.api.state.target.generation, 2, 'the fresh Room session applies after its read');
});

test('U23-P9 · read-only browsing keeps an actual background Refine then Send on A', async () => {
  const server = phoneServer();
  const a = roomRow(server.addClaude({ uuid: UUID(90), title: 'Manager-Session-430' }));
  const b = roomRow(server.addClaude({ uuid: UUID(91), title: 'Manager-Session-431' }));
  let releaseProvider, providerAsked = false;
  const provider = new Promise(resolve => { releaseProvider = resolve; });
  const rowsById = new Map([[a.executionId, a], [b.executionId, b]]);
  const ordinary = server.handle;
  server.handle = async (url, options = {}) => {
    const full = String(url);
    if (full === '/api/app/metadata') return jsonReply(metadataApi().get());
    if (full.startsWith('/api/v2/sessions/')) {
      const sid = decodeURIComponent(full.slice('/api/v2/sessions/'.length).split(/[?#]/)[0]);
      const row = rowsById.get(sid) || { id: sid, title: 'Session' };
      return jsonReply({ schemaVersion: 1, session: sessionOf(row) });
    }
    if (full.startsWith('/api/claude/context?')) {
      const history = '[USER]\nQuestion\n\n[ASSISTANT]\nAnswer';
      return jsonReply({ schemaVersion: 1, status: 'stored', historyMode: 'whole', history,
        historyBoundaries: [], historyTurns: 0, users: 0, historyBytes: Buffer.byteLength(history) });
    }
    if (full === '/api/note-writer') {
      providerAsked = true;
      return provider;
    }
    if (full === '/api/send') {
      server.requests.push({ url: full, method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : null });
      return jsonReply({ schemaVersion: 1, error: 'Inert host refusal' }, 409);
    }
    return ordinary(url, options);
  };
  const f = phoneRules(server, { refine: true, drafts: true });
  f.api.state.managers = [a, b];
  routeRoomSessions(f);
  await f.api.selectManager(a.executionId);
  f.storage.setItem('pane_m_v1:no_context', 'true');
  const raw = '  The complete dictated words before Refine Ω  ';
  const c = f.ctx.opcComposer.get();
  const view = f.ctx.opcComposerView.mount({ composer: c, box: 'main', textarea: f.el('draft'), document: f.doc });
  f.el('draft').value = raw;
  f.el('draft').dispatchEvent(new Event('input'));
  const draftId = c.state().shown.main;
  const running = f.api.refineSend('whole');
  await f.until(() => providerAsked, 'The real RA&S owner reached its held provider');
  const shownAfterQueue = c.state().shown.main;
  const revision = f.api.state.selectionRevision;
  await f.api.openSession({ type: 'open-session', schemaVersion: 1, session: {
    backend: 'claude', id: b.executionId, sessionRef: b.sessionRef, scopeRef: b.scopes[0].scopeRef,
    source: 'host', executionId: b.executionId, uuid: b.uuid, title: b.title,
    role: 'Manager', roleSource: 'host',
  } }, { readOnly: true });
  assert.equal(f.api.state.selected, a.executionId);
  assert.equal(f.api.state.target.id, a.executionId);
  assert.equal(f.api.state.selectionRevision, revision);
  assert.equal(c.state().shown.main, shownAfterQueue, 'browsing keeps the pill shown after RA&S queued');
  assert.equal(c.state().pills[draftId].text, raw);
  assert.equal(c.state().pills[draftId].phase, 'waiting');
  assert.equal(f.el('draft').value, '');
  assert.equal(f.el('draft').readOnly, false);
  const saved = JSON.parse(f.storage.getItem(f.ctx.opcComposer.KEY)).snapshot;
  const heldPill = saved.pills.find(pill => pill.id === draftId);
  assert.equal(heldPill.text, raw, 'the one snapshot keeps the exact words before delivery');
  assert.equal(heldPill.to.manager.id, a.executionId, 'the one snapshot keeps the captured destination');
  releaseProvider(jsonReply({ schemaVersion: 1, text: 'The complete refined response Ω' }));
  await running;
  await c.settled();
  const posts = server.requests.filter(request => request.url === '/api/send' && request.method === 'POST');
  assert.equal(posts.length, 1, 'Only the ordinary RA&S continuation attempts its Send');
  assert.equal(posts[0].body.target, 'role:primary', 'the Send uses the captured explicit target selector');
  assert.equal(posts[0].body.original, 'The complete refined response Ω');
  assert.equal(f.api.state.selected, a.executionId);
  assert.equal(c.state().pills[draftId].phase, 'failed', 'the existing fixture refusal is not an acknowledgement');
  assert.equal(c.state().pills[draftId].text, 'The complete refined response Ω', 'a failed Send keeps its words');
  assert.equal(c.state().pills[draftId].sendId, posts[0].body.messageUuid, 'a failed Send keeps its retained id');
  assert.equal(c.state().pills[draftId].to.manager.id, a.executionId, 'a failed Send keeps its captured destination');
  assert.equal(c.state().shown.main, shownAfterQueue, 'the unrelated shown pill survives that refusal');
  assert.ok(c.state().pills[shownAfterQueue], 'the new writing pill stays usable');
  view.destroy();
});

// ---- U23-P10 -----------------------------------------------------------------------------------

test('U23-P10 · selected-target D1 reads the recorded role, not the target or a Manager-looking title', async () => {
  const server = phoneServer();
  const a = roomRow(server.addClaude({ uuid: UUID(71), title: SEARCH_MANAGER + '411' }));
  const x = server.addOpenCode({ title: SEARCH_MANAGER + '412-e' });
  const f = phoneRules(server);
  f.api.state.managers = [a, x];
  routeRoomSessions(f);

  // Real inventory rows: a host Claude Manager and a genuine OpenCode Manager both record it.
  await f.api.selectManager(a.executionId);
  assert.equal(f.api.rules.managerChat(), true, 'a recorded host Manager is D1');
  await f.api.selectManager(x.id);
  assert.equal(f.api.state.target.role, 'Manager', 'the Room session carries the recorded Manager role');
  assert.equal(f.api.state.target.isManager, true);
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

test('U23-P10 · a recorded worker role with displayRole manager stays non-Manager', t => {
  const f = phoneRules(phoneServer());
  f.api.state.viewing = {backend:'claude', uuid:UUID(505), role:'worker', displayRole:'manager'};
  t.diagnostic(JSON.stringify({recordedRole:f.api.state.viewing.role,
    displayRole:f.api.state.viewing.displayRole, managerChat:f.api.rules.managerChat()}));
  assert.equal(f.api.rules.managerChat(), false, 'A recorded worker has no Manager read dots');
});

// ---- U23-P11 -----------------------------------------------------------------------------------

test('U23-P11 · Programs Read of a listed Manager B leaves A’s Send target and draft', async () => {
  const server = phoneServer();
  const a = roomRow(server.addClaude({ uuid: UUID(80), title: SEARCH_MANAGER + '420' }));
  const b = roomRow(server.addClaude({ uuid: UUID(81), title: SEARCH_MANAGER + '421' }));
  const f = phoneRules(server);
  f.api.state.managers = [a, b];
  routeRoomSessions(f);
  await f.api.selectManager(a.executionId);
  f.el('draft').value = '  A’s draft words 雪  ';
  f.storage.setItem('pane_m_v1:original', '  A’s original  ');
  const revision = f.api.state.selectionRevision;
  const messageFor = row => ({
    type: 'open-session', schemaVersion: 1,
    session: { backend: 'claude', id: row.executionId, sessionRef: row.sessionRef, scopeRef: row.scopes[0].scopeRef,
      executionId: row.executionId, uuid: row.uuid, source: 'host', title: row.title, label: 'Manager' },
  });

  // Read › on the listed Manager B while A is the selected Manager: B is viewed, never chosen.
  await f.api.openSession(messageFor(b));
  assert.equal(f.api.state.selected, a.executionId, 'Read › of a listed Manager never chooses it');
  assert.equal(f.api.state.target.id, a.executionId, 'the composer’s Send target stays A');
  assert.equal(f.api.state.selectionRevision, revision, 'and takes no selection revision');
  assert.equal(f.api.state.viewing?.executionId, b.executionId, 'B is the read-only conversation on screen');
  const chip = f.el('managers').querySelector('.m-viewer');
  assert.ok(chip, 'the viewed conversation has its own chip');
  assert.equal(chip.children[1].textContent, b.title, 'the chip names B');
  assert.equal(f.el('draft').value, '  A’s draft words 雪  ');
  assert.equal(f.storage.getItem('pane_m_v1:original'), '  A’s original  ');
  assert.equal(f.storage.getItem(TARGET_KEY), a.executionId);

  // Preserved control: Read › on the already-selected A only leaves the viewer.
  await f.api.openSession(messageFor(a));
  assert.equal(f.api.state.viewing, null, 'reading the selected Manager comes back to it');
  assert.equal(f.api.state.selected, a.executionId);
  assert.equal(f.el('draft').value, '  A’s draft words 雪  ');

  // The Manager stays one chip tap away: the chip still chooses B.
  await f.api.selectManager(b.executionId);
  assert.equal(f.api.state.selected, b.executionId);
  assert.equal(f.storage.getItem(TARGET_KEY), b.executionId);
});
