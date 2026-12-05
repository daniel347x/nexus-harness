'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const Core = require('../static/composer-core.js');

const copy = value => JSON.parse(JSON.stringify(value));
function observation(file, start, end, scope) {
  const source = fs.readFileSync(path.join(__dirname, file), 'utf8');
  const at = source.indexOf(start);
  assert.ok(at >= 0);
  const body = source.slice(at, source.indexOf(end, at));
  return Function(...Object.keys(scope), `return (${body.trim()});`)(...Object.values(scope));
}
function fixture() {
  let state = Core.initial(), reads = 0;
  const act = event => { state = Core.reduce(state, event).state; };
  act({type: 'openBox', box: 'main', kind: 'main'});
  act({type: 'type', pill: state.shown.main, text: 'Words before the conversation changes.'});
  const composer = {state() { reads++; return state; }};
  const element = {value: 'Words before the conversation changes.', id: 'm-draft', tagName: 'TEXTAREA',
    selectionStart: 6, selectionEnd: 12, scrollTop: 17, scrollHeight: 200, clientHeight: 100,
    dataset: {}, textContent: '', classList: {contains: () => false}};
  const document = {activeElement: element, querySelector: () => null, querySelectorAll: () => []};
  const api = {state: {selected: 'manager-a', target: {executionId: 'manager-a'}, follow: true},
    conversationKey: () => 'conversation-a'};
  const chat = {rows: new Map(), marks: new Map(), top: 0, hi: 0, reader: {backend: 'claude'}};
  const window = {opcComposer: {get: () => composer}};
  return {act, composer, api, chat, window, document, element,
    state: () => state, reads: () => reads,
    mutate() { state.pills[state.shown.main].text = 'A later in-place update.'; }};
}

test('the actual U29 browser snapshot reads the public core once and copies the ordered shown words', () => {
  const f = fixture(), snapshot = observation('u29-phone-fixture.js', 'function snapshot() {', '    function anchor()', {
    w: f.window, api: f.api, chat: () => f.chat, el: () => f.element, d: f.document, copy,
    nodeId: () => 1, anchor: () => null, reads: () => [], writes: () => [],
    emptyFrames: 0, mutations: [], errors: [],
  });
  const before = snapshot(), id = f.state().shown.main;
  assert.equal(f.reads(), 1);
  assert.equal(before.activeDraft, id);
  assert.equal(before.draft, f.element.value);
  assert.deepEqual(before.drafts.map(p => [p.id, p.text]), [[id, f.element.value]]);
  f.mutate();
  assert.equal(before.drafts[0].text, 'Words before the conversation changes.', 'the past snapshot owns copied values');
  assert.equal(snapshot().drafts[0].text, 'A later in-place update.');
  assert.equal(f.reads(), 2);
});

test('the actual phone conversation snapshot copies core records without requiring the deleted drafts API', () => {
  const f = fixture(), snapshot = observation('conversation-harness-browser.js', 'function snapshotConversationShell(){', '    const adapter=', {
    w: f.window, api: f.api, device: 'phone', chat: () => f.chat, el: () => f.element, d: f.document,
    reader: {datasets: new Map(), requests: [], library: {entries: {}}, mutations: [], receipts: []},
    HClone: copy, H: {bytes: value => JSON.stringify(value).length}, nodeId: () => 1, rect: () => ({}),
    storage: {snapshot: () => ({})}, id: 'phone-a',
  });
  const before = snapshot(), id = f.state().shown.main;
  assert.equal(f.reads(), 1);
  assert.deepEqual(before.draftRecords.map(p => [p.id, p.text]), [[id, f.element.value]]);
  assert.equal(before.draftText, f.element.value);
  assert.deepEqual(before.target, {selected: 'manager-a', executionId: 'manager-a'});
  f.mutate();
  assert.equal(before.draftRecords[0].text, 'Words before the conversation changes.');
  assert.equal(snapshot().draftRecords[0].text, 'A later in-place update.');
  assert.equal(f.reads(), 2);
});
