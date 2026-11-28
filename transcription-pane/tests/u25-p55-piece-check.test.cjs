'use strict';

// Scratch-branch evidence only. Reuse the actual viewer/model/reader/tracker loader,
// with a DOM journal entry for every class toggle, including a no-op toggle.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const {createRequire} = require('node:module');
const fixtureFile = path.join(__dirname, 'conversation-presenter.test.cjs');
const prefix = fs.readFileSync(fixtureFile, 'utf8').split("\ntest('U25 P2.1")[0];
assert.ok(prefix.includes('function actualFactory('));
const fixtureSource = prefix.replace(
  "toggle: (key, force = !this._classes.has(key)) => {",
  "toggle: (key, force = !this._classes.has(key)) => { record('toggle', this, key, !!force);");
assert.notEqual(fixtureSource, prefix, 'The fixture must journal unchanged role toggles too.');
const NOW = 1800000000000;
let now = NOW;
class FixtureDate extends Date {
  constructor(...args) { super(...(args.length ? args : [now])); }
  static now() { return now; }
}
const box = {exports: {}};
new Function('require', '__dirname', 'module', 'Date',
  fixtureSource + '\nmodule.exports = {actualFactory};')(
  createRequire(fixtureFile), __dirname, box, FixtureDate);
const {actualFactory} = box.exports;
const turns = ['turn-user', 'turn-final', 'turn-mid', 'turn-tools', 'turn-thinking'];
const hiding = ['event-silent', 'event-flagged', 'event-quiet'];
const plain = value => JSON.parse(JSON.stringify(value));
const mounted = f => Array.from(f.api.state.order, key => f.api.state.rows.get(key));
const at = (f, seq) => mounted(f).find(row => row.seq === seq);
const span = (lo, hi) => Array.from({length: hi - lo + 1}, (_, i) => lo + i);
function call(seq, status = 'pending-or-missing') {
  return {id: 'check-tool-' + seq, block: 0, callRef: 'check-call-' + seq,
    name: 'Read', status, previewData: null, inputBytes: 10, outputBytes: null,
    time: NOW / 1000 - 100, resultTime: status === 'stored' ? NOW / 1000 - 80 : null};
}
function event(f, seq, fields = {}) {
  const slot = ((seq % 120) + 120) % 120;
  const kind = slot === 0 ? 'user' : slot === 119 && seq < 840 ? 'result' : 'assistant';
  return f.event(seq, {kind, semanticKind: kind === 'result' ? 'receipt' : kind,
    text: kind === 'result' ? '' : 'Selected exact words ' + seq,
    prose: {availability: 'stored', hasProse: kind !== 'result'},
    time: NOW / 1000 - 500 + seq / 10, model: 'claude-opus-5-5', effort: 'high',
    calls: slot > 0 && slot % 30 === 0 ? [call(seq)] : [],
    ...(kind === 'result' ? {receipt: {status: 'completed'}} : {}), ...fields});
}
async function open({count = 960, limit = null, child = false, busy = true} = {}) {
  now = NOW;
  const f = actualFactory({limits: {maxResidentRows: limit}});
  Object.assign(f.data.descriptor, child
    ? {source: 'native', role: 'subagent', parentUuid: 'check-parent', agentId: 'check-child'}
    : {source: 'host', role: 'Manager'});
  Object.assign(f.reader.datasets.get(f.data.source).descriptor, f.data.descriptor);
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/tool-reading.js'), 'utf8'), f.ctx,
    {filename: 'tool-reading.js'});
  await f.open();
  f.api.state.liveState = {state: 'ready', activity: {state: busy ? 'tool' : 'idle'}};
  if (child) {
    f.api.state.childParent = {...f.data.descriptor, source: 'host', role: 'Manager',
      uuid: 'check-parent', sessionRef: 'check-parent-ref', parentUuid: null};
    f.api.state.parentLive = {background_tasks: {'check-child': {task_type: 'local_agent'}}};
    f.api.state.parentLiveAt = NOW;
  }
  f.patch(span(0, count - 1).map(seq => event(f, seq)), 'forward');
  assert.equal(mounted(f).length, count, 'Every actual model row must be mounted.');
  f.clear();
  return f;
}
function counts(f) {
  const rows = mounted(f), roleNodes = new Set(rows.map(row => row.node));
  const role = f.log.filter(entry => entry.kind === 'toggle' && roleNodes.has(entry.node) && turns.includes(entry.action));
  return {window: rows.length,
    roleRows: rows.filter(row => role.some(entry => entry.node === row.node)).map(row => row.seq),
    roleToggles: role.length,
    calls: new Set(f.log.filter(entry => entry.kind === 'toggle' && entry.action === 'running').map(entry => entry.node)).size};
}
function faces(f) {
  return JSON.stringify(mounted(f).map(row => ({seq: row.seq,
    classes: [...turns, ...hiding].filter(name => row.node.classList.contains(name)),
    role: row.role.textContent, model: row.model.textContent,
    calls: row.calls.map(c => ({id: c.id, running: c.running, marked: c.node.classList.contains('running'),
      title: c.node.children[0].textContent, time: c.time.textContent, tip: c.time.title, hidden: c.time.hidden}))})));
}
function fullEquivalent(f) {
  const before = faces(f);
  assert.equal(f.api.state.rolePatch, null, 'The synchronous page patch has already been consumed.');
  f.api.classify();
  assert.equal(faces(f), before, 'The actual full-region pass must agree with the incremental result.');
  f.clear();
}
function expectRows(f, expected, t) {
  const c = counts(f);
  assert.deepEqual(c.roleRows, expected);
  assert.equal(c.roleToggles, expected.length * turns.length, 'Merged regions visit a row only once.');
  t.diagnostic(JSON.stringify({window: c.window, roleRows: c.roleRows.length, callsVisited: c.calls,
    first: c.roleRows[0], last: c.roleRows.at(-1)}));
}

test('P5.5 check: one changed row deep in a long round visits only its region', async t => {
  const f = await open();
  const writes = [];
  let value = f.api.state.rolePatch;
  Object.defineProperty(f.api.state, 'rolePatch', {configurable: true,
    get: () => value, set: next => { writes.push(next); value = next; }});
  const log = f.patch([event(f, 421, {calls: [call(421)]})]);
  const patch = log.find(entry => entry.kind === 'publication' && entry.action === 'begin').detail;
  assert.equal(writes[0], patch, 'adoptFacts must receive the model publication itself.');
  assert.deepEqual(Array.from(patch.paint), ['u25-421']);
  assert.equal(writes.at(-1), null, 'classify consumes this page, not a future or previous one.');
  expectRows(f, span(361, 478), t);
  assert.equal(at(f, 421).node.classList.contains('turn-tools'), true);
  fullEquivalent(f);
});

test('P5.5 check: two distant changed rounds do not recolour the untouched middle', async t => {
  const f = await open();
  f.patch([event(f, 65, {calls: [call(65)]}), event(f, 785, {calls: [call(785)]})]);
  expectRows(f, [...span(1, 118), ...span(721, 838)], t);
  fullEquivalent(f);
});

test('P5.5 check: tail removal invalidates the new last answer even with its identical signature', async t => {
  const f = await open({limit: 960});
  f.patch([event(f, 950, {calls: [call(950)]})]);
  assert.equal(at(f, 949).node.classList.contains('turn-mid'), true);
  const signature = at(f, 949).signature;
  f.api.setFollow(false, {byScroll: true}); f.el('history-viewport').scrollTop = 0; f.clear();
  const log = f.patch(span(-10, -1).map(seq => event(f, seq)), 'older');
  const patch = log.find(entry => entry.kind === 'publication' && entry.action === 'begin').detail;
  assert.equal(patch.remove.filter(item => item.side === 'tail').length, 10);
  assert.equal(mounted(f).at(-1).seq, 949);
  assert.equal(at(f, 949).signature, signature);
  assert.equal(at(f, 949).node.classList.contains('turn-final'), true);
  expectRows(f, [...span(-10, -1), ...span(841, 949)], t);
  fullEquivalent(f);
});

test('P5.5 check: an identical rebound writes no role face but a running time still advances', async t => {
  const f = await open();
  const running = at(f, 930).calls[0], before = running.time.textContent;
  now += 1000;
  const log = f.patch([plain(at(f, 421).event)]);
  const patch = log.find(entry => entry.kind === 'publication' && entry.action === 'begin').detail;
  assert.deepEqual(Array.from(patch.rebound), ['u25-421']);
  assert.equal(patch.paint.length, 0);
  expectRows(f, [], t);
  const labels = new Set(mounted(f).flatMap(row => [row.role, row.model]));
  assert.equal(f.log.filter(entry => entry.kind === 'write' && labels.has(entry.node)).length, 0);
  assert.equal(f.log.filter(entry => entry.kind === 'toggle' && hiding.includes(entry.action)).length, 0);
  assert.notEqual(running.time.textContent, before);
  assert.equal(running.running, true);
  fullEquivalent(f);
});

test('P5.5 check: selected words survive an empty settle and the release paints once', async t => {
  const f = await open(), row = at(f, 421), prose = row.prose, words = prose.textContent;
  const oldHiding = hiding.map(name => row.node.classList.contains(name));
  f.select(prose);
  f.patch([event(f, 421, {text: '', prose: {availability: 'stored', hasProse: false}, calls: []})]);
  assert.ok(row.deferred);
  assert.equal(row.prose, prose);
  assert.equal(prose.textContent, words);
  assert.deepEqual(hiding.map(name => row.node.classList.contains(name)), oldHiding);
  assert.equal(f.log.filter(entry => entry.node === row.node && entry.kind === 'toggle' && hiding.includes(entry.action)).length, 0);
  fullEquivalent(f);
  f.select(null); f.api.flushRepaints();
  expectRows(f, span(361, 478), t);
  assert.equal(row.deferred, null);
  assert.equal(row.node.classList.contains('event-flagged'), true);
  assert.equal(prose.textContent, '');
  fullEquivalent(f);
  f.api.flushRepaints();
  assert.equal(counts(f).roleRows.length, 0, 'A redundant release must not publish another role repaint.');
});

test('P5.5 check: a round without any resident boundary reaches the window edges', async t => {
  const f = await open({count: 480});
  f.patch(mounted(f).map(row => event(f, row.seq, {kind: 'assistant', semanticKind: 'assistant',
    text: 'Boundary-free answer ' + row.seq, prose: {availability: 'stored', hasProse: true}, receipt: undefined})));
  f.clear();
  f.patch([event(f, 241, {kind: 'assistant', semanticKind: 'assistant', calls: [call(241)]})]);
  expectRows(f, span(0, 479), t);
  fullEquivalent(f);
});

test('P5.5 check: adding and removing a boundary updates exactly the joined neighbouring rounds', async t => {
  const f = await open();
  f.patch([event(f, 480, {kind: 'assistant', semanticKind: 'assistant', calls: [call(480)]})]);
  expectRows(f, span(480, 598), t);
  fullEquivalent(f);
  f.patch([event(f, 480)]);
  expectRows(f, span(480, 598), t);
  assert.equal(at(f, 480).role.textContent, 'You');
  fullEquivalent(f);
});

test('P5.5 check: idle and busy main-view ticks visit only the necessary calls', async t => {
  const f = await open();
  f.api.tickCallTimers(now);
  assert.equal(counts(f).calls, 3);
  assert.equal(counts(f).roleRows.length, 0);
  t.diagnostic('Busy main-view tick: 3 call visits in a 960-row window.');
  f.api.state.liveState.activity.state = 'idle'; f.clear(); f.api.tickCallTimers(now);
  assert.equal(counts(f).calls, 3, 'The idle transition must clear all previously running calls.');
  assert.equal(mounted(f).some(row => row.calls.some(c => c.running)), false);
  f.clear(); f.api.tickCallTimers(now);
  assert.equal(counts(f).calls, 0);
  t.diagnostic('Idle main-view tick after clearing: 0 call visits.');
  f.api.state.liveState.activity.state = 'tool'; f.clear(); f.api.tickCallTimers(now);
  assert.equal(counts(f).calls, 3);
  assert.equal(at(f, 930).calls[0].running, true);
});

test('P5.5 check: pending subagent calls in closed rounds stop and resume with the parent', async t => {
  const f = await open({child: true});
  const total = mounted(f).reduce((n, row) => n + row.calls.length, 0);
  assert.equal(total, 24);
  assert.equal(at(f, 30).calls[0].running, true);
  f.api.tickCallTimers(now);
  assert.equal(counts(f).calls, total);
  f.api.state.parentLive.background_tasks = {}; f.clear(); f.api.tickCallTimers(now);
  assert.equal(counts(f).calls, total);
  assert.equal(at(f, 30).calls[0].running, false);
  f.clear(); f.api.tickCallTimers(now);
  assert.equal(counts(f).calls, total, 'Stopped but pending calls still need the parent observation.');
  f.api.state.parentLive.background_tasks = {'check-child': {task_type: 'local_agent'}};
  f.clear(); f.api.tickCallTimers(now);
  assert.equal(counts(f).calls, total);
  assert.equal(at(f, 30).calls[0].running, true);
  t.diagnostic('Busy and idle subagent ticks each visit the 24 pending calls, not the 960 rows.');
});

test('P5.5 check: undefined connectivity is live, explicitly disconnected calls are pruned', async () => {
  const f = await open(), c = at(f, 930).calls[0];
  Object.defineProperty(c.node, 'isConnected', {configurable: true, value: undefined});
  f.api.tickCallTimers(now);
  assert.equal(c.running, true);
  assert.equal(f.api.state.runningCalls.has(c), true);
  Object.defineProperty(c.node, 'isConnected', {configurable: true, value: false});
  f.api.tickCallTimers(now);
  assert.equal(f.api.state.runningCalls.has(c), false);
  assert.equal(f.api.state.pendingCalls.has(c), false);
});

test('P5.5 check: new conversation views have new signatures and no old running-call ownership', async () => {
  const f = await open({child: true}), old = at(f, 30), oldCall = old.calls[0], oldFirst = at(f, 0);
  const next = {...f.data.descriptor, sessionRef: 'check-next-conversation', uuid: 'check-next-uuid'};
  Object.assign(f.reader.datasets.get(f.data.source).descriptor, next);
  await f.api.browse(next, null, null, {readOnly: true});
  assert.equal(old.node.isConnected, false);
  f.api.tickCallTimers(now);
  assert.equal(f.api.state.runningCalls.has(oldCall), false);
  assert.equal(f.api.state.pendingCalls.has(oldCall), false);
  f.api.state.childParent = {...next, source: 'host', role: 'Manager', uuid: 'check-parent',
    sessionRef: 'check-parent-ref', parentUuid: null};
  f.api.state.parentLive = {background_tasks: {'check-child': {task_type: 'local_agent'}}};
  f.api.state.parentLiveAt = NOW;
  f.patch(span(0, 9).map(seq => event(f, seq, {text: 'New conversation ' + seq})), 'forward');
  assert.notEqual(at(f, 0).node, oldFirst.node);
  for (const row of mounted(f)) assert.equal(row.roleSig, row.signature);
  assert.equal(f.api.state.rolePatch, null);
  assert.equal(f.api.state.roleChild, true);
  assert.equal(f.api.state.roleWho, 'Claude');
});
