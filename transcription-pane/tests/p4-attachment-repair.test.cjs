/* P4's repaired attachment boundary, through the complete desktop shell and its
 * real reader, model and presenter. The fixture supplies inert protocol replies,
 * not replacement selection or target handlers. conversation-selection.js is
 * loaded by u23-desktop-fixture.cjs before the shell.
 */
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const D = require('./u23-desktop-fixture.cjs');
const H = require('./conversation-harness.cjs');

const owner = f => f.api.u23Fixture.selection();
function managerReply(sessionId) {
  return {schemaVersion:1, backend:'opencode', sessionId,
    target:{backend:'opencode', sessionId, witness:'a'.repeat(64)},
    title:'Manager-Session-901', agent:'manager', directory:'/fixture/managers',
    createdAt:1792000000000, capabilities:{send:true, control:true, context:true},
    busy:false, observedAt:1792000600, model:null, context:null};
}
function managerFacts(sample) {
  Object.assign(sample.descriptor, {kind:'manager', role:'Manager', displayRole:'manager', manager:true});
}
function assertMounted(f, before) {
  assert.equal(f.counts.open, before.counts.open, 'Attachment opens no model');
  assert.equal(f.counts.close, before.counts.close, 'Attachment resets no model');
  assert.deepEqual(structuredClone(f.model.snapshot().binding), before.binding);
  assert.deepEqual(structuredClone(f.model.snapshot().coverage), before.coverage);
  assert.equal(f.el('history-viewport').scrollTop, before.scroll);
  for (const row of before.rows)
    assert.equal(f.api.state.rows.get(row.key)?.node, row.node, 'The same row stays mounted');
}

test('P4 repair · deliberate OpenCode attachment validates and hands off without reopening or changing drafts', async t => {
  const saved = {pane_draft_v1:'  Unsent words 雪  ', pane_originals_v1:'The full original.'};
  const storage = H.makeStorage(saved);
  const f = await D.fixture(t, {source:'opencode', rows:220, references:true, prepare:managerFacts,
    beforeCreate:(_context, dom) => { dom.doc.defaultView.localStorage = storage; },
    transport:r => r.path === '/api/opencode/manager' ?
      new Response(JSON.stringify(managerReply(r.query.id))) : undefined});
  assert.ok(f.api.state.session.manager?.target);
  assert.ok(f.api.state.viewOnly);
  const before = D.capture(f), mounted = f.api.state.session;
  f.api.u23Fixture.openManagerRow(D.copy(f.sample.descriptor));
  await f.pump();
  assertMounted(f, before);
  assert.equal(f.api.state.session, mounted, 'Validation adopts into the mounted session, not a new row object');
  assert.equal(f.api.state.viewOnly, null);
  const requests = f.requests.slice(before.requestAt);
  assert.equal(requests.filter(r => r.path === '/api/opencode/manager').length, 1);
  assert.ok(requests.every(r => r.method === 'GET'), 'Selection sends no text or control');
  assert.ok(f.messages.slice(before.messageAt).some(m => m.type === 'hello'),
    'The existing parent editor handshake is reached');
  for (const [key, value] of Object.entries(saved)) assert.equal(storage.getItem(key), value);
});

test('P4 repair · cached named-scope facts keep their role and attach the current main view', async t => {
  let recorded;
  const f = await D.fixture(t, {rows:220, references:true, scope:'named branch',
    prepare:sample => {
      recorded = D.copy(sample);
      sample.descriptor.role = null;
      sample.descriptor.displayRole = null;
      sample.descriptor.roleSource = null;
    },
    transport:r => r.path === '/api/conversation/binding' ?
      new Response(JSON.stringify(H.makeBindingReply(recorded, r.query))) : undefined});
  const session = f.api.state.session, cached = D.copy(session.descriptor);
  assert.match(cached.viewId, /:named branch:$/);
  assert.equal(cached.roleFacts.isManager, true);
  const main = session.scopes.find(s => s.label === 'main');
  f.data.descriptor.scopeRef = main.scopeRef;
  for (const event of f.data.events) event.scope = 'main';
  await f.api.browse(session, main, null, {readOnly:true});
  assert.equal(f.model.snapshot().lastError, null, 'The main page actually loaded');
  const before = D.capture(f), out = await f.api.browse(session, main, null, {readOnly:true});
  assert.equal(out.same, true);
  assertMounted(f, before);
  assert.equal(f.requests.length, before.requestAt, 'Attachment reads no transport');
  assert.equal(out.descriptor.viewId, 'host:' + f.sample.sessionKey + ':main:');
  assert.deepEqual(D.copy(out.descriptor.roleFacts), cached.roleFacts);
  for (const field of ['sessionKey', 'program', 'title', 'label'])
    assert.equal(out.descriptor[field], cached[field], 'Recorded fact is preserved: ' + field);
  assert.deepEqual(D.copy(session.descriptor), cached, 'The cached recorded descriptor is not rewritten');
});

for (const readOnly of [true, false])
  test('P4 repair · a stale supplied browse intent changes no shell state · readOnly ' + readOnly, async t => {
    const f = await D.fixture(t, {source:'host-replay', rows:220, references:true});
    const selection = owner(f), stale = selection.begin('show');
    await f.api.browse(D.copy(f.peer.descriptor), null, null, {readOnly:true});
    const before = D.capture(f), session = f.api.state.session, mark = f.api.state.viewOnly;
    const snapshot = D.copy(selection.snapshot());
    const out = await f.api.browse(D.copy(f.sample.descriptor), null, null, {readOnly, intent:stale});
    assert.equal(out.outcome, 'superseded');
    assert.equal(f.api.state.session, session);
    assert.equal(f.api.state.viewOnly, mark);
    assertMounted(f, before);
    assert.deepEqual(D.copy(selection.snapshot()), snapshot);
    assert.equal(f.requests.length, before.requestAt);
    assert.equal(f.messages.length, before.messageAt);
  });

for (const failure of [false, true])
  test('P4 repair · late attached Manager validation cannot publish after a newer read-only press · failure ' + failure, async t => {
    let hold = false, release;
    const f = await D.fixture(t, {source:'opencode', rows:220, references:true, prepare:managerFacts,
      transport:r => {
        if (r.path !== '/api/opencode/manager') return undefined;
        if (hold) return new Promise(resolve => { release = resolve; });
        return new Response(JSON.stringify(managerReply(r.query.id)));
      }});
    const session = f.api.state.session, validated = D.copy(session.manager), before = D.capture(f);
    hold = true;
    f.api.u23Fixture.openManagerRow(D.copy(f.sample.descriptor));
    await f.observe(() => !!release, 'The deliberate attached choice is held at its real Manager GET');
    const out = await f.api.browse(session, f.api.state.scope, null, {readOnly:true});
    assert.equal(out.same, true);
    const chosen = D.copy(owner(f).snapshot()), error = session.managerError;
    release(failure ? new Response(JSON.stringify({status:'not-manager', error:'Fixture late refusal'}), {status:409}) :
      new Response(JSON.stringify({...managerReply(session.id), title:'Late Manager title'})));
    await f.pump();
    assertMounted(f, before);
    assert.ok(f.api.state.viewOnly);
    assert.deepEqual(D.copy(owner(f).snapshot()), chosen);
    assert.deepEqual(D.copy(session.manager), validated, 'The old read publishes no capability or context');
    assert.equal(session.managerError, error, 'The old failure publishes no error or revocation');
    assert.deepEqual(f.messages.slice(before.messageAt), [], 'The old read reaches no editor handshake');
  });
