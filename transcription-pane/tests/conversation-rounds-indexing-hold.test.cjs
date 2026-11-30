'use strict';

// Script only model, marks and transport boundaries; projection, adapters and counting are shipped code.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const asset = name => path.join(__dirname, '../static', name);
const {createConversationRounds} = require(asset('conversation-rounds.js'));
const {normalizePage} = require(asset('conversation-reader.js'));
const sessions = fs.readFileSync(asset('sessions.js'), 'utf8');
// conversation-selection.js: not executed here (source-text assertions only)
const plain = value => JSON.parse(JSON.stringify(value));

function loadSeen() {
  const context = vm.createContext({setTimeout, clearTimeout, queueMicrotask, performance});
  vm.runInContext(fs.readFileSync(asset('seen-latest.js'), 'utf8'), context, {filename: 'seen-latest.js'});
  return context.opcSeenLatest;
}
const previousSeen = globalThis.opcSeenLatest;
globalThis.opcSeenLatest = loadSeen();
test.after(() => {
  if (previousSeen === undefined) delete globalThis.opcSeenLatest;
  else globalThis.opcSeenLatest = previousSeen;
});

function page(events = [], extra = {}) {
  return {schemaVersion: 1, backend: 'claude', source: 'host', sessionRef: 'session_fixture',
    scopeRef: 'scope_fixture', fileEpoch: 'epoch_fixture', status: 'complete',
    events, hasMore: false, rowsAhead: false, nextCursor: null, ...extra};
}
function reply(seq = 0) {
  return {seq, uuid: 'reply_fixture_' + seq, recordRef: 'record_fixture_' + seq, kind: 'assistant',
    time: 1700000000 + seq, text: 'A real pending reply', calls: [], partial: false,
    semanticKind: 'assistant', prose: {availability: 'stored', hasProse: true},
    star: {key: 'item:claude:cc-fixture@reply_fixture_' + seq, ref: 'ref_fixture_' + seq}};
}
function receipt(seq = 1) {
  return {seq, uuid: 'receipt_fixture_' + seq, recordRef: 'record_receipt_' + seq, kind: 'result',
    time: 1700000000 + seq, text: '', calls: [], semanticKind: 'receipt',
    prose: {availability: 'stored', hasProse: false}, receipt: {subtype: 'success', is_error: false}};
}
const finished = () => [reply(), receipt()];
const indexing = () => page([], {status: 'indexing', rowsAhead: true, hasMore: true});
function validating() {
  const result = page([], {source: 'native', status: 'validating', hasMore: false});
  delete result.rowsAhead;
  return result;
}

function programs({oc = false} = {}) {
  const start = sessions.indexOf('    function unreadActivity(');
  const end = sessions.indexOf("    // A Manager row's count beside its name:", start);
  assert.ok(start >= 0 && end > start, 'the shipped Programs adapter window exists');
  const script = [], requests = [], changes = [];
  const document = {revision: 'same_marks_revision', marked: true, since: 0, isRead: () => false};
  const store = {peek: async () => document};
  const row = {id: 'ses_fixture123', sessionRef: 'session_fixture',
    scopes: [{scopeRef: 'scope_fixture', label: 'main'}], generation: 1, fileEpoch: 'epoch_fixture',
    updatedAt: 1700000001, liveState: {last_activity_at: 1700000001, state: 'idle'}};
  const key = oc ? 'opencode:ses_fixture123' : 'claude:cc-fixture';
  const context = vm.createContext({URLSearchParams, Map, Number, Date, JSON,
    sidebarOnly: true, state: {}, view: {parent: {}}, ref: value => typeof value === 'string',
    descriptorOf: value => ({backend: value.backend === 'opencode' ? 'opencode' : 'claude', history: false}),
    liveOf: value => value.liveState, inventory: () => changes.push('changed'),
    detailWant() {}, isSelected: () => false, opcMarks: {kind: () => store},
    opcConversationRounds: {createConversationRounds},
    async json(url) {
      requests.push(url);
      assert.ok(script.length, 'the Programs owner asked for an unscripted page');
      const result = script.shift();
      if (result instanceof Error) throw result;
      return result;
    },
    envelope: value => normalizePage(value), row, key, oc});
  vm.runInContext(sessions.slice(start, end), context, {filename: 'sessions.js Programs window'});
  const owner = vm.runInContext('rowRounds(row, key, oc)', context);
  return {row, script, requests, changes, owner,
    signature: () => vm.runInContext('unreadSig(row, oc)', context),
    refresh: () => vm.runInContext('unreadRead(row, key, oc, unreadSig(row, oc))', context),
    total: () => plain(owner.total())};
}

test('CV-261 Programs retries a host indexing hold at the next refresh with the same unread signature', async t => {
  const f = programs(), sig = f.signature();
  f.script.push(indexing(), page(finished()));
  await f.refresh();
  const first = f.total(), firstRequests = f.requests.length, firstChanges = f.changes.length;
  await f.refresh();
  const after = f.total();
  t.diagnostic(JSON.stringify({first, after, firstRequests, requests: f.requests.length}));
  assert.equal(first.complete, false, 'an indexing prefix is not a certified zero');
  assert.equal(first.unread, null, 'the hold retains the earlier unknown count');
  assert.equal(firstRequests, 1, 'the hold itself asks for no second page');
  assert.equal(firstChanges, 0, 'an unchanged count emits no host change');
  assert.equal(f.signature(), sig, 'the source finishes without changing unreadSig');
  assert.equal(f.requests.length, 2, 'the next existing refresh reads again');
  assert.deepEqual({complete: after.complete, unread: after.unread}, {complete: true, unread: 1});
});

test('CV-261 Programs does not certify a native validating hold without rowsAhead', async t => {
  const f = programs();
  f.script.push(validating(), page(finished()));
  await f.refresh();
  const first = f.total(), firstRequests = f.requests.length;
  await f.refresh();
  t.diagnostic(JSON.stringify({first, after: f.total(), firstRequests, requests: f.requests.length}));
  assert.equal(first.complete, false, 'validating is a hold even when hasMore is false');
  assert.equal(first.unread, null);
  assert.equal(firstRequests, 1);
  assert.equal(f.requests.length, 2);
  assert.deepEqual({complete: f.total().complete, unread: f.total().unread}, {complete: true, unread: 1});
});

test('CV-261 Programs keeps an earlier complete number but withdraws certification on a new activity hold', async t => {
  const f = programs();
  f.script.push(page(finished()), indexing(), page([...finished(), reply(2), receipt(3)]));
  await f.refresh();
  assert.deepEqual({complete: f.total().complete, unread: f.total().unread}, {complete: true, unread: 1});
  f.row.liveState.last_activity_at++;
  await f.refresh();
  const held = f.total(), heldChanges = f.changes.length;
  await f.refresh();
  t.diagnostic(JSON.stringify({held, after: f.total(), requests: f.requests.length}));
  assert.equal(held.unread, 1, 'the last good number survives the hold');
  assert.equal(held.complete, false, 'the last good number is no longer certified');
  assert.equal(heldChanges, 1, 'the hold does not notify a value change');
  assert.equal(f.requests.length, 3, 'the held new signature was not certified');
  assert.deepEqual({complete: f.total().complete, unread: f.total().unread}, {complete: true, unread: 2});
});

for (const control of [
  {name: 'Claude terminal empty', oc: false, extra: {rowsAhead: false, hasMore: false}},
  {name: 'Claude metadata-only terminal empty', oc: false, extra: {rowsAhead: false, hasMore: true}},
  {name: 'OpenCode terminal empty', oc: true, extra: {backend: 'opencode', source: 'opencode', rowsAhead: false, hasMore: false}}
]) {
  test('CV-261 terminal control: ' + control.name + ' still certifies Programs', async () => {
    const f = programs({oc: control.oc});
    f.script.push(page([], control.extra));
    await f.refresh();
    assert.deepEqual({complete: f.total().complete, unread: f.total().unread}, {complete: true, unread: 0});
    await f.refresh();
    assert.equal(f.requests.length, 1, 'a truthful end keeps the existing same-signature shortcut');
  });
}

function viewer({archive = null} = {}) {
  const context = vm.createContext({setTimeout, clearTimeout});
  for (const name of ['conversation-row.js', 'seen-latest.js', 'conversation-rounds.js']) {
    vm.runInContext(fs.readFileSync(asset(name), 'utf8'), context, {filename: name});
  }
  const doc = {hidden: false, defaultView: {frameElement: null, IntersectionObserver: class { observe() {} }}};
  const viewport = {ownerDocument: doc, getClientRects: () => [{}],
    getBoundingClientRect: () => ({top: 0, bottom: 200, height: 200})};
  const tracker = context.opcSeenLatest.create(viewport);
  const listeners = new Set();
  const resident = reply(4);
  const run = {order: [resident.recordRef], rowsById: new Map([[resident.recordRef,
    {seq: resident.seq, event: resident, signature: JSON.stringify(resident)}]]),
    epoch: 'epoch_fixture', coverage: {atEnd: true}};
  const model = {snapshot: () => run,
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    patch() { for (const fn of listeners) fn({phase: 'rows', prepend: [], append: [], upsert: [], remove: []}); }};
  const descriptor = {key: ['claude:cc-fixture', archive ? 'history' : 'live', 'main'],
    projection: {backend: 'claude', history: !!archive}, archive, manager: true};
  const marks = {available: true, watch() {}, isRead: () => false};
  const script = [], requests = [], changes = [];
  const host = {nodeOf: () => null, tracker: () => tracker, tasks: () => [],
    epoch: () => run.epoch, outlineEnd: () => 4, keepReading: () => true,
    validPage: (value, epoch) => Array.isArray(value?.events) && value.fileEpoch === epoch &&
      value.sessionRef === 'session_fixture' && value.scopeRef === 'scope_fixture',
    async readPage(request) {
      requests.push({...request});
      assert.ok(script.length, 'the viewer asked for an unscripted page');
      const result = script.shift();
      if (result instanceof Error) throw result;
      return result;
    },
    changed(grew) { changes.push(grew); }};
  const owner = context.opcConversationRounds.createConversationRounds({
    model, descriptor: () => descriptor, marks: () => marks, host});
  return {model, script, requests, changes, host, owner};
}

test('CV-261 terminal control: History rowsAhead zero still completes an ordinary archive outline', async () => {
  const f = viewer({archive: {unit: 'fixture_archive'}});
  f.script.push(page([], {backend: 'history', source: 'history', rowsAhead: 0, hasMore: false}));
  await f.owner.start();
  assert.equal(f.owner.outline().complete, true);
  assert.equal(f.owner.outline().state, 'completeThrough');
  assert.equal(f.owner.outline().failed, false);
  assert.equal(f.requests.length, 1);
  assert.equal(f.requests[0].lean, false, 'History stays on ordinary pages');
  await f.owner.start();
  assert.equal(f.requests.length, 1);
  f.owner.dispose();
});

test('CV-261 terminal control: native complete empty with diagnostics still completes the outline', async () => {
  const f = viewer(), terminal = page([], {source: 'native', status: 'complete', hasMore: true});
  delete terminal.rowsAhead;
  f.script.push(terminal);
  await f.owner.start();
  assert.equal(f.owner.outline().complete, true);
  assert.equal(f.owner.outline().state, 'completeThrough');
  assert.equal(f.owner.outline().failed, false);
  assert.equal(f.requests.length, 1);
  f.owner.dispose();
});

test('CV-261 viewer hold waits for a model patch or foreground start, not its own changed notification', async t => {
  const f = viewer();
  f.host.changed = grew => { f.changes.push(grew); f.owner.rounds(); };
  f.script.push(indexing(), indexing(), validating());
  await f.owner.start({background: true});
  const o = f.owner.outline();
  t.diagnostic(JSON.stringify({state: o.state, complete: o.complete, failed: o.failed, requests: f.requests.length}));
  assert.equal(o.state, 'reading', 'a hold below the resident target is not completeThrough');
  assert.equal(o.complete, false);
  assert.equal(o.failed, false);
  assert.equal(o.error, null);
  assert.equal(o.tried, true);
  assert.equal(o.ready, false);
  assert.equal(o.completeThrough, 0);
  assert.equal(o.end, 0);
  assert.equal(o.items.length, 0);
  assert.equal(o.view, null);
  assert.equal(f.owner.total().complete, false);
  assert.equal(f.requests.length, 1, 'the synchronous rounds notification cannot re-enter the held walk');
  assert.equal(Object.keys(o).length, 14, 'the hold adds no public outline field');
  await f.owner.start({background: true});
  assert.equal(f.requests.length, 1, 'another unchanged background start also waits');
  f.model.patch();
  await f.owner.start({background: true});
  assert.equal(f.requests.length, 2, 'an existing model patch admits one more read');
  await f.owner.start();
  assert.equal(f.requests.length, 3, 'a foreground start admits one more read without a patch');
  assert.equal(o.state, 'reading');
  assert.equal(o.complete, false);
  assert.equal(o.failed, false);
  assert.equal(f.owner.total().complete, false);
  assert.deepEqual(f.changes, [false, false, false]);
  f.owner.dispose();
});
