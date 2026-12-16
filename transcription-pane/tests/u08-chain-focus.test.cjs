'use strict';
// Owner-logic guards for the U08 chain. These VM cases edit response destinations and a chain focus witness.
// They are not the actual sessions-document or browser proof; that is tests/u08-chain-focus.html.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const {pane} = require('./pane-fixture.cjs');
const app = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');

function hold() {
  let release, reject;
  const promise = new Promise((resolve, deny) => { release = resolve; reject = deny; });
  return {promise, release, reject};
}
function owner(name) {
  const start = app.search(new RegExp('(?:async )?function ' + name + '\\('));
  assert.ok(start >= 0, name + ' exists');
  return app.slice(start, app.indexOf('\n}', start) + 2);
}

test('loadFirstMessages fill keeps a destination edited during the read and still fills an untouched one', async () => {
  const pending = hold(), elements = new Map();
  const nm = id => {
    if (!elements.has(id)) elements.set(id, {value: '', selectionStart: 0, selectionEnd: 0,
      setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }});
    return elements.get(id);
  };
  const context = vm.createContext({nm, state: {}, claudeRequest: () => pending.promise});
  vm.runInContext(__u13Reader+'\n'+owner('loadFirstMessages'), context);
  const done = context.loadFirstMessages(true);
  const manager = nm('claude-first-manager'), sub = nm('claude-first-sub');
  manager.value = 'NEWER MANAGER WORDS'; manager.setSelectionRange(6, 6);
  pending.release({manager: 'OLD MANAGER DEFAULT', subSession: 'OLD SUB DEFAULT'});
  await done;
  assert.equal(manager.value, 'NEWER MANAGER WORDS');
  assert.equal(manager.selectionStart, 6);
  assert.equal(sub.value, 'OLD SUB DEFAULT');
});

test('openNewSub does not replace words typed during the first-message read or move that caret', async () => {
  const pending = hold();
  const document = {activeElement: {id: 'body'}}, child = {activeElement: {id: 'old'}};
  const box = {value: '', selectionStart: 0, selectionEnd: 0, ownerDocument: child, focuses: 0,
    focus() { this.focuses++; document.activeElement = this; },
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; this.ranged = true; }};
  const form = {hidden: true, dataset: {}, ownerDocument: child};
  const elements = new Map([['claude-new-sub-form', form], ['claude-new-sub-text', box], ['claude-new-sub-title', {textContent: ''}]]);
  const context = vm.createContext({
    document, nm: id => elements.get(id) || null, $: () => ({contentWindow: {opcSidebar: {managerNames: () => ['Manager-Session-247']}}}),
    state: {backend: 'claude'}, placeNewBox() {}, newManagerStatus() {}, newManagerRuntime() {},
    loadFirstMessages: () => pending.promise.then(() => ({subSession: 'TEMPLATE THAT MUST NOT WIN'})),
    managerOrder: () => ({nextSub: () => ({id: '247-a', parent: 'Manager-Session-247', name: 'Manager-Session-247-a'}), opening: text => text}),
  });
  vm.runInContext(__u13Reader+'\n'+['windowOverBox', 'openNewSub'].map(owner).join('\n'), context);
  const done = context.openNewSub();
  assert.equal(form.hidden, false, 'the form is visible while the default read waits');
  box.value = 'before after'; box.setSelectionRange(7, 7); box.ranged = false;
  child.activeElement = box;
  pending.release();
  await done;
  assert.equal(box.value, 'before after');
  assert.equal(box.selectionStart, 7);
  assert.equal(box.focuses, 0, 'a newer edit is not sent to the template end');
  assert.equal(box.ranged, false);
});

test('untouched openNewSub still fills and focuses', async () => {
  const document = {activeElement: {id: 'body'}}, child = {activeElement: {id: 'old'}};
  const box = {value: '', selectionStart: 0, selectionEnd: 0, ownerDocument: child, focuses: 0,
    focus() { this.focuses++; child.activeElement = this; },
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }};
  const form = {hidden: true, dataset: {}, ownerDocument: child};
  const elements = new Map([['claude-new-sub-form', form], ['claude-new-sub-text', box], ['claude-new-sub-title', {textContent: ''}]]);
  const context = vm.createContext({
    document, nm: id => elements.get(id) || null, $: () => ({contentWindow: {opcSidebar: {managerNames: () => ['Manager-Session-247']}}}),
    state: {backend: 'claude'}, placeNewBox() {}, newManagerStatus() {}, newManagerRuntime() {},
    loadFirstMessages: async () => ({subSession: 'Saved opening'}),
    managerOrder: () => ({nextSub: () => ({id: '247-a', parent: 'Manager-Session-247', name: 'Manager-Session-247-a'}), opening: text => text}),
  });
  vm.runInContext(__u13Reader+'\n'+['windowOverBox', 'openNewSub'].map(owner).join('\n'), context);
  await context.openNewSub();
  assert.equal(box.value, 'Saved opening');
  assert.equal(box.focuses, 1);
  assert.equal(box.selectionStart, 'Saved opening'.length);
});

test('Send keeps a passed chain witness and still returns focus for an ordinary click', async () => {
  const chained = pane(); chained.box.value = 'hello\n\nworld';
  let chainedFocus = 0; chained.box.focus = () => { chainedFocus++; };
  const newer = { id: 'part-text' };
  chained.ctx.document.activeElement = newer;
  await chained.api.send(undefined, false, { id: 'ras-button' });
  const sent = chained.requests.find(row => row[0] === '/api/send');
  assert.ok(sent, 'one explicit POST /api/send');
  assert.equal(sent[1].submitted, 'hello\n\nworld');
  assert.equal(chained.box.value, '', 'the ordinary Send still completes');
  assert.equal(chainedFocus, 0, 'a later phase must not treat the newer field as fresh permission');

  const ordinary = pane(); ordinary.box.value = 'hello\n\nworld';
  let ordinaryFocus = 0; ordinary.box.focus = () => { ordinaryFocus++; };
  ordinary.ctx.document.activeElement = ordinary.box;
  await ordinary.api.send();
  assert.ok(ordinary.requests.find(row => row[0] === '/api/send'));
  assert.equal(ordinaryFocus, 1, 'an ordinary uncovered Send still returns focus');
});

test('RA&S passes Refine\'s captured focus into Send so a newer field is not recaptured', async () => {
  const pending = hold();
  let entered = false;
  const f = pane({responseHook: async () => {
    entered = true;
    await pending.promise;
    return {ok: true, json: async () => ({schemaVersion: 1, text: 'Cleaned words.'}), text: async () => JSON.stringify({schemaVersion: 1, text: 'Cleaned words.'})};
  }});
  // Claude Refine requires an explicit context choice; with a selected host Manager target, RA&S sends to session:<targetRef>.
  f.storage.set('pane_claude_no_context_v1', 'true');
  const uuid = '11111111-1111-4111-8111-111111111111', ref = c => c.repeat(32);
  f.api.state.claudeTarget = { schemaVersion: 1, backend: 'claude', source: 'host', scope: 'main',
    targetRef: ref('T'), storeRef: ref('S'), sessionRef: ref('J'), scopeRef: ref('M'), leafRef: ref('L'), fileEpoch: ref('E'),
    uuid, leafUuid: null, executionId: 'cc-' + uuid, generation: 1, role: 'Manager', title: 'Registered Manager',
    capabilities: { nativeInput: true, controls: true } };
  f.box.value = 'Original words';
  f.box.selectionEnd = f.box.value.length;
  const started = {id: 'ras-button'};
  f.ctx.document.activeElement = started;
  let focuses = 0;
  f.box.focus = () => { focuses++; f.ctx.document.activeElement = f.box; };
  const done = f.ctx.refineAndSend('refine');
  for (let i = 0; i < 200 && !entered; i++) await new Promise(resolve => setImmediate(resolve));
  assert.ok(entered, 'Refine reached the provider call');
  const newer = {id: 'part-text', value: 'before after'};
  f.ctx.document.activeElement = newer;
  pending.release();
  await done; await tick();
  assert.equal(focuses, 0, 'Send must not focus the transcript from a field chosen during Refine');
  assert.ok(f.requests.some(row => row[0] === '/api/send'), 'the chain still performs one ordinary Send');
  const body = f.requests.find(row => row[0] === '/api/send')[1];
  assert.equal(body.submitted, 'Cleaned words.');
  assert.equal(body.target, 'session:' + ref('T'));
});
const tick = async () => { for (let i = 0; i < 8; i++) await new Promise(resolve => setImmediate(resolve)); };
