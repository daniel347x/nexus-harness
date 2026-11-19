// U13 G1: one page-result normalizer. Fixtures are the real envelope shapes, not live stores.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {normalizePage, classifyTransport, classifyGap, isTerminalHistory, resolveBinding, createConversationReader} = require('../static/conversation-reader.js');

const row = (extra = {}) => ({seq: 0, uuid: 'row-1', rowId: 'row-1', semanticKind: 'user', prose: {availability: 'stored', hasProse: true}, aliases: ['native-1'], text: 'kept', ...extra});

function historyPage(extra = {}) {
  return {schemaVersion: 1, backend: 'history', source: 'history', sessionRef: 'h_key', scopeRef: 'h_scope', fileEpoch: 'h_epoch',
    events: [row({seq: 4})], hasMore: false, nextCursor: null, deltaCursor: null, rowsAhead: 0, status: 'complete', change: 'snapshot', busy: false,
    role: 'conductor', roleSource: 'archive', program: '6MU3WV', ...extra};
}
function hostPage(extra = {}) {
  return {schemaVersion: 1, backend: 'claude', source: 'host', sessionRef: 'host-sess', scopeRef: 'host-scope', fileEpoch: 'host-epoch',
    targetRef: 'tgt', leafRef: 'leaf', executionId: 'cc-11111111-1111-1111-1111-111111111111', generation: 2, role: 'Manager',
    events: [row()], hasMore: false, nextCursor: null, deltaCursor: 'host-delta', rowsAhead: false, status: 'complete', change: 'snapshot',
    indexingContinuation: null, eventUpdates: [], summaryUpdates: [], ...extra};
}
function nativePage(extra = {}) {
  return {schemaVersion: 1, backend: 'claude', sessionRef: 'native-sess', scopeRef: 'native-scope', fileEpoch: 'native-epoch',
    events: [row({seq: 1})], hasMore: true, nextCursor: 'native-next', deltaCursor: 'native-delta', status: 'complete', change: 'snapshot',
    sourceProgress: {kind: 'native-transcript', status: 'complete', indexedRecords: 2}, ...extra};
}
function openCodePage(extra = {}) {
  return {schemaVersion: 1, backend: 'opencode', source: 'opencode', sessionRef: 'ses_fixture01', scopeRef: 'main', fileEpoch: 'oc_epoch',
    events: [row({seq: 3, semanticKind: 'assistant'})], hasMore: false, nextCursor: null, deltaCursor: 'oc-delta', rowsAhead: false,
    status: 'complete', change: 'snapshot', sessionInfo: {id: 'ses_fixture01', title: 'Fixture'}, ...extra};
}

test('History end is forward exhaustion, not a delta: atEnd, no rebind, rows kept', () => {
  const page = normalizePage(historyPage(), {backend: 'history', sessionRef: 'h_key', scopeRef: 'h_scope', epoch: 'h_epoch', fromSeq: 4, page: true});
  assert.equal(page.outcome, 'ok');
  assert.equal(page.coverage.atEnd, true);
  assert.equal(page.deltaCursor, null);
  assert.equal(page.metadataContinuation, null);
  assert.equal(isTerminalHistory(page), true);
  assert.equal(page.rows[0].semanticKind, 'user');
  assert.deepEqual(page.rows[0].aliases, ['native-1']);
  assert.equal(page.rows[0].text, 'kept');
  assert.equal(page.roleFacts.isManager, false);
  assert.equal(page.roleFacts.role, 'conductor');
  assert.equal(page.program, '6MU3WV');
  assert.deepEqual(page.fromSeq, {fromSeq: 4, sessionRef: 'h_key', scopeRef: 'h_scope', epoch: 'h_epoch'});
});

test('a History middle page is not terminal, and a null delta is not "not at end"', () => {
  const page = normalizePage(historyPage({hasMore: true, nextCursor: 'fwd', events: [row({seq: 1})]}), {backend: 'history', page: true});
  assert.equal(page.coverage.atEnd, false);
  assert.equal(page.forwardCursor, 'fwd');
  assert.equal(page.deltaCursor, null);
  assert.equal(isTerminalHistory(page), false);
});

test('host tail keeps its delta and still reports forward exhaustion', () => {
  const page = normalizePage(hostPage(), {backend: 'claude', source: 'host', sessionRef: 'host-sess', scopeRef: 'host-scope', epoch: 'host-epoch', page: true});
  assert.equal(page.coverage.atEnd, true);
  assert.equal(page.deltaCursor, 'host-delta');
  assert.equal(isTerminalHistory(page), false);
  assert.equal(page.roleFacts.isManager, true);
  assert.equal(page.roleFacts.provenance, 'host');
  assert.equal(page.actualView.generation, 2);
});

test('native transcript and OpenCode pages pass epoch and rows through; no invented epoch', () => {
  const native = normalizePage(nativePage(), {backend: 'claude', sessionRef: 'native-sess', scopeRef: 'native-scope', epoch: 'native-epoch', page: true});
  assert.equal(native.epoch, 'native-epoch');
  assert.equal(native.coverage.atEnd, false);
  assert.equal(native.coverage.newerKnown, true);
  assert.equal(native.sourceProgress.kind, 'native-transcript');
  const replay = normalizePage(nativePage({change: 'append', hasMore: false, nextCursor: null, events: [row({seq: 8})]}), {backend: 'claude', page: true});
  assert.equal(replay.coverage.atEnd, true);
  assert.equal(replay.processObservation.change, 'append');
  const oc = normalizePage(openCodePage({hasMore: true, nextCursor: 'more', rowsAhead: true}), {backend: 'opencode', sessionRef: 'ses_fixture01', epoch: 'oc_epoch', page: true});
  assert.equal(oc.epoch, 'oc_epoch');
  assert.equal(oc.coverage.atEnd, false);
  assert.equal(oc.coverage.newerKnown, true);
  assert.equal(oc.deltaCursor, 'oc-delta');
});

test('the same server reply is the same outcome whichever shell used to swap code and status', () => {
  const body = {schemaVersion: 1, backend: 'claude', status: 'stale-epoch', error: 'epoch changed'};
  const desktop = classifyTransport(409, body);
  const phone = classifyTransport(409, body);
  assert.deepEqual(desktop, phone);
  assert.equal(desktop.outcome, 'changedBinding');
  assert.equal(desktop.httpStatus, 409);
  assert.equal(desktop.serverStatus, 'stale-epoch');
  for (const status of ['stale', 'stale-generation', 'gap', 'reload-required', 'changed-index', 'generation', 'target-mismatch', 'view-only', 'exit']) {
    assert.equal(classifyTransport(409, {status}).outcome, 'changedBinding', status);
    assert.equal(classifyTransport(200, {status}).outcome, 'changedBinding', status + ' on 200');
  }
  assert.equal(classifyTransport(404, {status: 'missing', error: 'gone'}).outcome, 'missing');
  assert.equal(classifyTransport(502, {status: 'read-failure'}).outcome, 'unavailable');
  assert.equal(classifyTransport(503, {status: 'unavailable'}).outcome, 'unavailable');
  assert.equal(classifyTransport(200, historyPage()).outcome, 'ok');
});

test('invalid protocol data is an error, never a valid empty page', () => {
  for (const bad of [null, '[]', [], {schemaVersion: 2, backend: 'history', events: []}, {schemaVersion: 1, backend: 'history', events: 'nope'}, {schemaVersion: 1, backend: 'history'}]) {
    assert.throws(() => normalizePage(bad, {backend: 'history', page: true}), error => {
      assert.equal(error.outcome, 'unavailable');
      assert.equal(error.rows, undefined);
      assert.notEqual(error.outcome, 'ok');
      return true;
    });
  }
});

test('a stale or foreign response is changedBinding and carries no rows to apply', () => {
  assert.throws(() => normalizePage(historyPage(), {backend: 'history', sessionRef: 'other', page: true}), error => {
    assert.equal(error.outcome, 'changedBinding');
    assert.equal(error.rows, undefined);
    return true;
  });
  assert.throws(() => normalizePage(hostPage(), {backend: 'claude', epoch: 'other-epoch', page: true}), error => {
    assert.equal(error.outcome, 'changedBinding');
    assert.equal(error.rows, undefined);
    return true;
  });
  assert.throws(() => normalizePage(hostPage({generation: 9}), {backend: 'claude', generation: 2, page: true}), error => {
    assert.equal(error.outcome, 'changedBinding');
    return true;
  });
  assert.throws(() => normalizePage(historyPage({status: 'stale-epoch', events: []}), {backend: 'history', page: true}), error => {
    assert.equal(error.outcome, 'changedBinding');
    assert.equal(error.rows, undefined);
    return true;
  });
});

test('unknown role is not Manager; a program is kept only as a known program:CORE fact', () => {
  const unknown = normalizePage(hostPage({role: 'unknown'}), {backend: 'claude', page: true});
  assert.equal(unknown.roleFacts.role, 'unknown');
  assert.equal(unknown.roleFacts.isManager, false);
  const titled = normalizePage(historyPage({program: 'Manager-Session-274', role: undefined, roleSource: undefined}), {backend: 'history', page: true});
  assert.equal(titled.program, null);
  assert.equal(titled.roleFacts.isManager, false);
  const prefixed = normalizePage(historyPage({program: 'program:6MU3WV'}), {backend: 'history', page: true});
  assert.equal(prefixed.program, '6MU3WV');
});

test('two readers of the same envelope get the same facts', () => {
  const expected = {backend: 'history', sessionRef: 'h_key', scopeRef: 'h_scope', epoch: 'h_epoch', page: true};
  assert.deepEqual(normalizePage(historyPage(), expected), normalizePage(historyPage(), expected));
});

test('gap classification is HTTP 502 or an aborted read, not the swapped status field', () => {
  assert.equal(classifyGap({status: 502, name: 'Error'}).wait, true);
  assert.equal(classifyGap({name: 'AbortError', status: 0}).wait, true);
  assert.equal(classifyGap({httpStatus: 404, status: 'missing'}).wait, false);
  assert.equal(classifyGap({code: 409, status: 'stale-epoch', httpStatus: 409}).wait, false);
  assert.equal(classifyGap({code: 409, status: 'stale-epoch', httpStatus: 409}).outcome, null);
});

test('resolveBinding returns the route outcome and never an empty success', async () => {
  const ok = {schemaVersion: 1, backend: 'conversation', outcome: 'ok',
    descriptor: {viewId: 'history:claude:cc-11111111-1111-1111-1111-111111111111', sessionKey: 'claude:cc-11111111-1111-1111-1111-111111111111',
      roleFacts: {role: 'manager', provenance: 'archive', isManager: true, isMain: true}, program: '6MU3WV', title: 'Fixture', label: 'Fixture'},
    binding: {projection: 'history', sessionRef: 'h_key', scopeRef: 'h_scope'}, error: null};
  const fetch = async () => ({status: 200, text: async () => JSON.stringify(ok)});
  const found = await resolveBinding({projection: 'history', sessionKey: 'claude:cc-11111111-1111-1111-1111-111111111111'}, {scope: 'main'}, {fetch});
  assert.equal(found.outcome, 'ok');
  assert.equal(found.descriptor.program, '6MU3WV');
  const missing = await resolveBinding({projection: 'history', sessionKey: 'claude:cc-11111111-1111-1111-1111-111111111111'}, {}, {
    fetch: async () => ({status: 404, text: async () => JSON.stringify({schemaVersion: 1, backend: 'conversation', outcome: 'missing', descriptor: null, binding: null, error: 'gone'})}),
  });
  assert.equal(missing.outcome, 'missing');
  assert.equal(missing.descriptor, null);
  assert.equal(missing.binding, null);
  const broken = await resolveBinding({projection: 'host', sessionKey: 'claude:cc-11111111-1111-1111-1111-111111111111'}, {}, {
    fetch: async () => ({status: 200, text: async () => 'not-json'}),
  });
  assert.equal(broken.outcome, 'unavailable');
  assert.equal(broken.binding, null);
});

test('phone end-join consumes coverage.atEnd and does not require a delta', () => {
  const source = fs.readFileSync(path.join(__dirname, '../static/m.js'), 'utf8');
  const later = source.slice(source.indexOf('async function pageLater'), source.indexOf('function readingAnchor'));
  assert.match(later, /isTerminalHistory\(normalized\)/);
  assert.doesNotMatch(later, /data\.deltaCursor && \(!events\.length/);
  const latest = source.slice(source.indexOf('function phoneLatest'), source.indexOf('function followCheck'));
  assert.match(latest, /chat\?\.terminal \|\| chat\?\.reader\?\.backend === 'history'/);
});

test('createConversationReader.read normalizes one fetched page and refuses a foreign body', async () => {
  const reader = createConversationReader({fetch: async () => ({ok: true, status: 200, text: async () => JSON.stringify(openCodePage())})});
  const page = await reader.read({viewId: 'opencode:ses_fixture01', binding: {backend: 'opencode', sessionRef: 'ses_fixture01', scopeRef: 'main', fileEpoch: 'oc_epoch'}, purpose: 'page'});
  assert.equal(page.outcome, 'ok');
  assert.equal(page.actualView.sessionRef, 'ses_fixture01');
  const foreign = createConversationReader({fetch: async () => ({ok: true, status: 200, text: async () => JSON.stringify(historyPage())})});
  await assert.rejects(() => foreign.read({viewId: 'opencode:ses_fixture01', binding: {backend: 'opencode', sessionRef: 'ses_fixture01'}, purpose: 'page'}), error => error.outcome === 'changedBinding');
});

