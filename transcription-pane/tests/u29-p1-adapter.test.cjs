'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createNodePhone, copy} = require('./u29-phone-fixture.js');
const {phoneServer, UUID, OC_ID} = require('./u23-phone-fixture.cjs');

const bindingCases = [
  ['U29-N01', 'host Manager', {backend: 'claude', source: 'host', uuid: UUID(901), executionId: 'cc-' + UUID(901),
    sessionRef: 'host_session', scopes: [{label: 'main', scopeRef: 'host_scope'}]},
  {projection: 'host', sessionKey: 'claude:cc-' + UUID(901), scope: 'main', backend: 'claude',
    sessionRef: 'host_session', scopeRef: 'host_scope', executionId: 'cc-' + UUID(901)}],
  ['U29-N02', 'OpenCode Manager', {backend: 'opencode', id: OC_ID(902), sessionId: OC_ID(902)},
    {projection: 'opencode', sessionKey: 'opencode:' + OC_ID(902), scope: 'main', backend: 'opencode',
      source: 'opencode', sessionRef: OC_ID(902), scopeRef: 'main'}],
  ['U29-N03', 'host Claude viewer', {backend: 'claude', source: 'host', uuid: UUID(903), executionId: 'cc-' + UUID(903),
    sessionRef: 'viewer_host_session', scopeRef: 'viewer_host_scope'},
  {projection: 'host', sessionKey: 'claude:cc-' + UUID(903), scope: 'main', backend: 'claude',
    sessionRef: 'viewer_host_session', scopeRef: 'viewer_host_scope', executionId: 'cc-' + UUID(903)}],
  ['U29-N04', 'native Claude viewer', {backend: 'claude', source: 'native', uuid: UUID(904),
    sessionRef: 'native_session', scopeRef: 'native_scope'},
  {projection: 'native', sessionKey: 'claude:cc-' + UUID(904), scope: 'main', backend: 'claude',
    sessionRef: 'native_session', scopeRef: 'native_scope'}],
  ['U29-N05', 'native subagent viewer', {backend: 'claude', source: 'native', parentUuid: UUID(905), agentId: 'u29_child',
    sessionRef: 'child_session', scopeRef: 'child_scope'},
  {projection: 'native', sessionKey: 'claude:cc-' + UUID(905) + '/agent-u29_child', scope: 'main', backend: 'claude',
    sessionRef: 'child_session', scopeRef: 'child_scope'}],
  ['U29-N06', 'OpenCode viewer', {backend: 'opencode', sessionRef: OC_ID(906)},
    {projection: 'opencode', sessionKey: 'opencode:' + OC_ID(906), scope: 'main', backend: 'opencode',
      source: 'opencode', sessionRef: OC_ID(906), scopeRef: 'main'}],
  ['U29-N07', 'History viewer', {backend: 'history', key: 'opencode:' + OC_ID(907), sessionRef: 'archive_session', scopeRef: 'archive_scope'},
    {projection: 'history', sessionKey: 'opencode:' + OC_ID(907), scope: 'main', backend: 'history', source: 'history',
      key: 'opencode:' + OC_ID(907), sessionRef: 'archive_session', scopeRef: 'archive_scope'}],
];

for (const [id, label, input, expected] of bindingCases) {
  test(id + ' · P1.1 · chatBinding carries ' + label + ' identity and reader address', async t => {
    const f = await createNodePhone();
    t.after(() => f.dispose());
    assert.equal(typeof f.api.rules.chatBinding, 'function', 'P1 must expose the real phone binding adapter');
    const actual = copy(f.api.rules.chatBinding(copy(input)));
    for (const [name, value] of Object.entries(expected)) assert.deepEqual(actual[name], value, name);
  });
}

test('U29-N08 · P1.1 · each constructor owns a real model and passes the injected byte limits', async t => {
  const server = phoneServer(), a = server.addClaude({uuid: UUID(908)}), b = server.addOpenCode({id: OC_ID(908)});
  const f = await createNodePhone({server, limits: {maxWindowBytes: 32768, pageRows: 10}});
  t.after(() => f.dispose());
  f.api.bindManager(a, true);
  const manager = f.api.state.chat;
  assert.ok(manager.model, 'Claude Manager must own the shared model');
  assert.equal(manager.model.snapshot().limits.maxWindowBytes, 32768);
  assert.equal(manager.model.snapshot().limits.maxResidentRows, null);
  assert.equal(manager.model.snapshot().limits.pageRows, 10);
  f.api.state.managers = [a, b];
  await f.api.selectManager(b.id);
  assert.ok(f.api.state.chat.model, 'OpenCode Manager must own the shared model');
  f.api.openSession({schemaVersion: 1, type: 'open-session', session: {
    backend: 'claude', source: 'host', uuid: a.uuid, executionId: a.executionId, sessionRef: a.sessionRef,
    scopeRef: a.scopes[0].scopeRef, label: 'Session',
  }}, {readOnly: true});
  assert.ok(f.api.state.viewing.chat.model, 'Viewer must own the shared model');
  assert.equal(typeof f.api.state.viewing.chat.model.resync, 'function', 'This is the actual C3 model API');
});

test('U29-N08-default · P1.1 · the phone leaves Q1 at 16 MiB with no row cap', async t => {
  const server = phoneServer(), a = server.addClaude({uuid: UUID(909)});
  const f = await createNodePhone({server});
  t.after(() => f.dispose());
  f.api.bindManager(a, true);
  assert.ok(f.api.state.chat.model, 'The bound chat must own the real model');
  assert.equal(f.api.state.chat.model.snapshot().limits.maxWindowBytes, 16 * 1024 * 1024);
  assert.equal(f.api.state.chat.model.snapshot().limits.maxResidentRows, null);
});

function watchClose(chat) {
  assert.ok(chat?.model, 'The outgoing chat must carry its actual model');
  const patches = [];
  chat.model.subscribe(patch => patches.push(copy(patch)));
  return () => {
    assert.equal(patches.filter(patch => patch.phase === 'close').length, 1, 'Exactly the discarded model is closed');
    assert.equal(chat.model.snapshot().status, 'closed');
    assert.equal(chat.model.snapshot().order.length, 0);
  };
}

for (const backend of ['claude', 'opencode']) test('U29-N09-' + backend + ' · P1.1 · Manager replacement closes its old model', async t => {
  const server = phoneServer(), a = backend === 'claude' ? server.addClaude({uuid: UUID(910)}) : server.addOpenCode({id: OC_ID(910)});
  const b = backend === 'claude' ? server.addClaude({uuid: UUID(911)}) : server.addOpenCode({id: OC_ID(911)});
  const f = await createNodePhone({server});
  t.after(() => f.dispose());
  f.api.state.managers = [a, b];
  await f.api.selectManager(a.executionId || a.id);
  const check = watchClose(f.api.state.chat);
  await f.api.selectManager(b.executionId || b.id);
  check();
});

for (const action of ['another viewer', 'leave viewer', 'Manager choice']) test('U29-N10-' + action.replaceAll(' ', '-') + ' · P1.1 · discarded viewer closes on ' + action, async t => {
  const server = phoneServer(), manager = server.addClaude({uuid: UUID(912)});
  const first = server.addClaude({uuid: UUID(913), role: 'worker'}), second = server.addClaude({uuid: UUID(914), role: 'worker'});
  const f = await createNodePhone({server});
  t.after(() => f.dispose());
  f.api.state.managers = [manager];
  await f.api.selectManager(manager.executionId);
  const open = row => f.api.openSession({schemaVersion: 1, type: 'open-session', session: {
    backend: 'claude', source: 'host', uuid: row.uuid, executionId: row.executionId,
    sessionRef: row.sessionRef, scopeRef: row.scopes[0].scopeRef, label: 'Worker', role: 'worker',
  }}, {readOnly: true});
  open(first);
  const check = watchClose(f.api.state.viewing.chat);
  if (action === 'another viewer') open(second);
  else if (action === 'leave viewer') await f.api.leaveViewer();
  else await f.api.selectManager(manager.executionId);
  check();
});

test('U29-N11 · P1.1/P1.2 · actual m.html loads the model after its reader and before m.js', () => {
  const html = fs.readFileSync(path.join(__dirname, '../static/m.html'), 'utf8');
  const scripts = [...html.matchAll(/<script\s+src="([^"]+)"/g)].map(match => match[1]);
  const reader = scripts.indexOf('/conversation-reader.js'), model = scripts.indexOf('/conversation.js');
  assert.ok(model >= 0, 'm.html must name the real conversation.js asset');
  assert.equal(model, reader + 1, 'The model loads directly after the shared reader');
  assert.ok(model < scripts.indexOf('/conversation-selection.js'));
  assert.ok(model < scripts.indexOf('/m.js'));
});
