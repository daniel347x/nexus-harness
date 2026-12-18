'use strict';
// Operation-boundary checks lift the current owners unchanged. The actual main() and host/caret traces also run
// in reply-desktop.html and note-editor.html; these VM tests are not browser or native keyboard evidence.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const {pane} = require('./pane-fixture.cjs');
const app = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
function owner(name) {
  const start = app.search(new RegExp('(?:async )?function ' + name + '\\('));
  assert.ok(start >= 0, name + ' exists');
  return app.slice(start, app.indexOf('\n}', start) + 2);
}
function hold() {
  let release;
  const promise = new Promise(resolve => { release = resolve; });
  return {promise, release};
}
function focusFixture() {
  const document = {activeElement: {id: 'body'}}, frame = {}, box = {value: 'unsent words', focuses: 0, focus() { this.focuses++; document.activeElement = this; }};
  const context = vm.createContext({document, $: id => id === 'transcript' ? box : frame, state: {},
    wire() {}, loadAppModelCatalog: async () => {}, initializeClaudeJournal() {}, status() {}, setInterval() {}, pollClaudeManager() {},
    loadSessions() {}, pollWatcher() {}, renderOlderManager() {}, drafts: null,
    olderManagerView: () => ({choice: {kind: 'go'}, info: {sendable: true, id: 'current'}, verdict: {current: '2'}}),
    currentManagerFrame: () => ({open: () => true}), revokeManagerAuthority() {}});
  vm.runInContext(__u13Reader+'\n'+['windowOverBox', 'draftText', 'main', 'moveToCurrentManager'].map(owner).join('\n'), context);
  return {document, frame, box, context};
}

for (const covering of ['reply', 'item note', 'session note', 'new focus', 'none']) {
  test('main: held validation preserves ' + covering, async () => {
    const f = focusFixture(), pending = hold();
    let entered = false;
    f.context.initializeTargetState = async () => { entered = true; await pending.promise; };
    const done = f.context.main();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(entered, true, 'the owner is suspended in its awaited validation');
    assert.equal(f.box.focuses, 0, 'no early focus while validation is pending');
    if (covering === 'reply') f.context.opcReply = {isOpen: () => true};
    if (covering === 'item note') f.context.opcNoteEditor = {isOpen: () => true};
    if (covering === 'session note') f.frame.contentWindow = {opcNoteEditor: {isOpen: () => true}};
    if (covering === 'new focus') f.document.activeElement = {id: 'search'};
    const chosen = f.document.activeElement;
    pending.release(); await done;
    assert.equal(f.box.focuses, covering === 'none' ? 1 : 0);
    assert.equal(f.document.activeElement, covering === 'none' ? f.box : chosen);
  });
}

test('independent startup owners do not share focus permission or validation completion order', async () => {
  const a = focusFixture(), b = focusFixture(), pa = hold(), pb = hold();
  a.context.initializeTargetState = () => pa.promise; b.context.initializeTargetState = () => pb.promise;
  const da = a.context.main(), db = b.context.main();
  a.context.opcNoteEditor = {isOpen: () => true};
  pb.release(); await db; pa.release(); await da;
  assert.equal(a.box.focuses, 0); assert.equal(b.box.focuses, 1);
});

test('actual OpenCode acceptance publishes authority without focusing the draft; both acceptance owners remain focus-free', async () => {
  const sid = 'ses_focus001';
  const f = pane(), pending = hold();
  let focuses = 0;
  f.box.focus = () => focuses++;
  f.ctx.fetch = async url => {
    if (String(url) !== '/api/v2/sessions/' + encodeURIComponent(sid)) throw new Error('unexpected request ' + url);
    await pending.promise;
    const session = {
      id: sid, runtime: 'opencode', role: 'manager', is_manager: true,
      seat: null, holds_seat: false, is_primary: false, state: 'open',
      close_requested_at: null, title: 'Manager', display_name: 'Manager',
    };
    return {ok: true, status: 200, json: async () => ({ok: true, session, context: null, source: 'room', copy: 'live'})};
  };
  const chosen = {id: 'new editor'}; f.ctx.document.activeElement = chosen;
  const accepted = f.api.acceptOpenCodeManager(sid);
  assert.ok(f.api.state.targetValidationAbort, 'validation is actually awaiting transport');
  pending.release(); await accepted;
  assert.equal(f.api.state.ocManagerTarget.sessionId, sid);
  assert.equal(focuses, 0); assert.equal(f.ctx.document.activeElement, chosen);
  // Claude's full validation and revision/generation cases remain in target.test.cjs. Neither acceptance owner
  // nor its completion render is allowed to introduce an automatic draft focus.
  for (const name of ['acceptClaudeTarget', 'acceptOpenCodeManager']) assert.doesNotMatch(owner(name), /\.focus\(/);
});

for (const covering of ['reply', 'item note', 'session note', 'new focus', 'none']) {
  test('Refine completion preserves ' + covering + ' while still applying its result', async () => {
    const pending = hold();
    let entered = false, focuses = 0;
    const f = pane({responseHook: async () => { entered = true; await pending.promise; return {ok: true, json: async () => ({schemaVersion: 1, text: 'Cleaned words.'})}; }});
    f.storage.set('pane_claude_no_context_v1', 'true');
    f.box.value = 'Original words'; f.box.selectionEnd = f.box.value.length;
    f.ctx.document.activeElement = f.box; f.box.focus = () => focuses++;
    const done = f.api.refine();
    while (!entered) await new Promise(resolve => setImmediate(resolve));
    if (covering === 'reply') f.ctx.opcReply = {isOpen: () => true};
    if (covering === 'item note') f.ctx.opcNoteEditor = {isOpen: () => true};
    if (covering === 'session note') f.el('claude-sessions-frame').contentWindow = {opcNoteEditor: {isOpen: () => true}};
    if (covering === 'new focus') f.ctx.document.activeElement = {id: 'settings input'};
    const chosen = f.ctx.document.activeElement;
    pending.release(); await done;
    assert.equal(f.box.value, 'Cleaned words.');
    assert.equal(focuses, covering === 'none' ? 1 : 0); assert.equal(f.ctx.document.activeElement, chosen);
  });
}

function launchFormFixture() {
  const document = {activeElement: {id: 'body'}}, elements = new Map(), pending = hold();
  const nm = id => {
    if (!elements.has(id)) elements.set(id, {value: '', dataset: {}, ownerDocument: document, focuses: 0,
      focus() { this.focuses++; document.activeElement = this; }, setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }});
    return elements.get(id);
  };
  const context = vm.createContext({document, nm, $: () => ({}), state: {backend: 'claude'},
    placeNewBox() {}, isClaudeManager: () => false, newManagerStatus() {},
    loadFirstMessages: () => pending.promise.then(() => ({subSession: 'First message'})), claudeRequest: () => pending.promise.then(() => ({})),
    managerOrder: () => ({nextSub: () => ({id: '2-a', parent: '2', name: 'Manager-Session-2-a'}), opening: text => text}), newManagerRuntime() {}});
  vm.runInContext(__u13Reader+'\n'+['windowOverBox', 'openNewManager', 'openNewSub'].map(owner).join('\n'), context);
  return {document, nm, context, pending};
}
for (const name of ['openNewManager', 'openNewSub']) {
  for (const covering of ['item note', 'new focus', 'framed focus', 'none']) {
    test(name + ': delayed form opening preserves ' + covering, async () => {
      const f = launchFormFixture(), childDocument = {activeElement: {id: 'old child field'}};
      if (covering === 'framed focus') {
        f.nm('claude-new-manager-form').ownerDocument = childDocument;
        f.nm('claude-new-sub-form').ownerDocument = childDocument;
      }
      const done = f.context[name]();
      // ↳'s focus goes to the reason's own box (the words Dan dictates), under the same guards.
      const field = f.nm(name === 'openNewManager' ? 'claude-new-name' : 'claude-new-sub-added');
      assert.equal(field.focuses, 0, 'the real form owner is suspended before its focus');
      if (covering === 'item note') f.context.opcNoteEditor = {isOpen: () => true};
      if (covering === 'new focus') f.document.activeElement = {id: 'new input'};
      if (covering === 'framed focus') childDocument.activeElement = {id: 'new child input'};
      f.pending.release(); await done;
      assert.equal(field.focuses, covering === 'none' ? 1 : 0);
    });
  }
}
