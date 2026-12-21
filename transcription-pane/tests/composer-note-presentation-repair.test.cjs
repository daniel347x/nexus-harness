const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const {page, settle, read} = require('./dictation-scopes-fixture.cjs');

test('the note writer picker keeps its completed block count and outcome while the core awaits selection', async () => {
  const f = page({writerText: '<<<NOTE-BLOCK>>>\nFirst block.\n<<<NOTE-BLOCK>>>\nSecond block.\n<<<NOTE-BLOCK>>>\nThird block.'});
  const E = f.ctx.opcNoteEditor, c = f.ctx.opcComposer.get();
  E.open({title: 'Writer note', key: 'session:claude:composer-picker', text: '',
    context: {session: 'session:claude:sess1'}, save: async () => true});
  f.q('.opc-note-write').click();
  await settle(10);
  assert.ok(f.q('.opc-note-picker'));
  assert.equal(f.document.body.querySelectorAll('.opc-note-block').length, 3);
  assert.equal(f.q('.opc-note-picker-ok').textContent, 'OK · 0 of 3');
  assert.match(f.q('.opc-note-status').textContent, /^Wrote 3 short blocks in \d+ s \(/);
  assert.match(f.q('.opc-note-picker-head').textContent, /^Wrote 3 short blocks in \d+ s \(/);
  assert.equal(f.q('.opc-note-delete').disabled, true);
  // A later core publication must not replace the picker outcome with a
  // generic still-running write status either.
  c.annotate(c.state().shown['note:session:claude:composer-picker'], {fixtureObservation: true});
  assert.match(f.q('.opc-note-status').textContent, /^Wrote 3 short blocks in \d+ s \(/);
  f.q('.opc-note-picker-cancel').click(); await c.settled(); E.close(); await c.destroy();
});

for (const visible of [false, true]) test('a removed borrowing note realm unsubscribes before parent publications continue · ' + (visible ? 'open window' : 'closed window'), async () => {
  const parent = page(), child = page(), listeners = new Map();
  child.ctx.parent = parent.ctx;
  child.ctx.addEventListener = (type, fn) => {
    if (!listeners.has(type)) listeners.set(type, new Set());
    listeners.get(type).add(fn);
  };
  // The original child module has not opened or subscribed. Load the same real
  // module with lifecycle events observable, as a browser realm would provide.
  vm.runInContext(process.env.COMPOSER_NOTE_EDITOR_SOURCE ?
    fs.readFileSync(process.env.COMPOSER_NOTE_EDITOR_SOURCE, 'utf8') : read('note-editor.js'), child.ctx);
  const E = child.ctx.opcNoteEditor, c = parent.ctx.opcComposer.get();
  E.open({title: 'Borrowed note', key: 'session:removed-realm', text: 'Exact saved words.', save: async () => true});
  if (!visible) { child.q('.opc-note-save').click(); await c.settled(); }
  assert.equal(E.isOpen(), visible);
  for (const fn of listeners.get('pagehide') || []) fn({persisted: false});
  // A removed frame no longer has its parent Window and cannot create a fresh
  // crypto-backed owner. Its former parent remains a valid, working page.
  let abandonedOwnerAttempts = 0;
  child.ctx.parent = child.ctx;
  child.ctx.crypto = {randomUUID() { abandonedOwnerAttempts++; throw Error('A removed realm tried to create another owner'); }};
  assert.doesNotThrow(() => c.plus('main'));
  assert.equal(abandonedOwnerAttempts, 0, 'Cleanup is required even if the parent isolates subscriber exceptions');
  assert.equal(c.state().owner, true);
  if (visible) {
    child.ctx.parent = parent.ctx;
    for (const fn of listeners.get('pageshow') || []) fn({persisted: true});
    assert.equal(child.q('.opc-note-text').value, 'Exact saved words.');
    E.close();
  }
  await c.destroy();
});
