'use strict';
// Owner-logic guards for the U08 chain. These VM cases edit response destinations and a chain focus witness.
// They are not the actual sessions-document or browser proof; that is tests/u08-chain-focus.html.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const {pane, streamResponse, messageEvents} = require('./pane-fixture.cjs');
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

test('legacy Send keeps a passed chain witness and still returns focus for an ordinary click', async () => {
  const appSend = owner('send');
  function harness(chainFocus) {
    const box = {value: 'hello\n\nworld', focuses: 0, focus() { this.focuses++; }};
    const witness = {id: 'ras-button'}, newer = {id: 'part-text'};
    const ctx = {
      document: {activeElement: chainFocus === undefined ? box : newer},
      state: {draftRevision: 0, target: {id: 'ses_fixture', title: 'fixture', agent: 'manager'}, targetSource: 'manual', watcher: {revision: 3}, backend: 'opencode'},
      $: id => id === 'transcript' ? box : {},
      status() {}, confirm: () => true,
      ls: {get: () => 'manual', set() {}},
      K: {targetMode: 'mode', lastSent: 'last', draft: 'draft'}, draftTimer: null,
      oc: async () => ({data: {}}),
      fetch: async () => ({ok: true, json: async () => ({data: {id: 'fixture-id'}, thinking: 'unchanged'})}),
      navigator: {clipboard: {writeText: async () => {}}},
      retainOriginal: () => true, copyText: async () => true, setTimeout() {}, clearTimeout() {}, refreshContext() {},
      drafts: null, replySends: new Set(), replySendWaiters: new Set(), windowOverBox: () => false,
      draftChanged() {}, saveDraft: () => true, clearSavedDraft() {}, draftText: () => box.value, draftWho: () => '',
      clearSentDraft() { box.value = ''; return true; }, freezeRefineTarget: () => ({draftId: null}),
    };
    vm.createContext(ctx);
    vm.runInContext(__u13Reader+'\n'+appSend, ctx);
    return {ctx, box, witness, newer};
  }
  const chained = harness(true);
  await chained.ctx.send(undefined, false, chained.witness);
  assert.equal(chained.box.focuses, 0, 'a later phase must not treat the newer field as fresh permission');
  assert.equal(chained.box.value, '', 'the ordinary Send still completes');
  const ordinary = harness(undefined);
  await ordinary.ctx.send();
  assert.equal(ordinary.box.focuses, 1, 'an ordinary uncovered Send still returns focus');
});

test('RA&S passes Refine\'s captured focus into Send so a newer field is not recaptured', async () => {
  const pending = hold();
  let entered = false;
  const f = pane({responseHook: async () => {
    entered = true;
    await pending.promise;
    return streamResponse(messageEvents({stop_reason: 'end_turn', content: [{type: 'text', text: 'Cleaned words.'}]}));
  }});
  f.box.value = 'Original words';
  f.box.selectionEnd = f.box.value.length;
  const started = {id: 'ras-button'};
  f.ctx.document.activeElement = started;
  let focuses = 0;
  f.box.focus = () => { focuses++; f.ctx.document.activeElement = f.box; };
  f.api.state.target = {id: 'ses_fixture', title: 'fixture', agent: 'manager'};
  f.api.state.targetSource = 'manual';
  f.api.state.watcher = {revision: 3};
  const originalFetch = f.ctx.fetch;
  f.ctx.fetch = async (url, options) => {
    if (String(url).includes('/api/session/') && String(url).includes('/message')) return {ok: true, json: async () => ({data: []})};
    return originalFetch(url, options);
  };
  const done = f.ctx.refineAndSend('refine');
  while (!entered) await new Promise(resolve => setImmediate(resolve));
  const newer = {id: 'part-text', value: 'before after'};
  f.ctx.document.activeElement = newer;
  pending.release();
  await done;
  assert.equal(focuses, 0, 'Send must not focus the transcript from a field chosen during Refine');
  assert.ok(f.requests.some(row => row[0] === '/api/send'), 'the chain still performs one ordinary Send');
  const body = f.requests.find(row => row[0] === '/api/send')[1];
  assert.equal(body.text, 'Cleaned words.');
});
