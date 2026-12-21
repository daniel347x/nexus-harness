'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {page, settle} = require('./dictation-scopes-fixture.cjs');

test('the real Note Save closes at admission while its existing saver waits and keeps the exact one-snapshot submission until acknowledgement', async () => {
  const f = page(), key = 'item:claude:sess1@note-admission', c = f.ctx.opcComposer.get();
  let release, entered = false;
  const pending = new Promise(resolve => {release = resolve;});
  f.ctx.opcNoteEditor.open({key, title: 'Note', text: '', save: async text => {
    entered = true; assert.equal(text, 'Exact pending note words.'); return pending;
  }});
  const boxId = c.state().stack.at(-1), id = c.state().shown[boxId], box = f.q('textarea');
  box.value = 'Exact pending note words.'; box.fire('input');
  f.q('.opc-note-save').click();
  assert.equal(f.ctx.opcNoteEditor.isOpen(), false);
  await settle();
  assert.equal(entered, true);
  assert.ok(f.ctx.opcNoteEditor.pending().includes(key));
  const p = c.state().pills[id], saved = JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot.pills.find(p => p.id === id);
  assert.equal(p.text, 'Exact pending note words.');
  assert.ok(p.sendId);
  assert.equal(saved.text, p.text); assert.equal(saved.sendId, p.sendId);
  assert.equal(Object.values(c.state().pills).filter(p => p.box === boxId && p.text === saved.text).length, 1);
  release(true); await c.settled();
  assert.equal(c.state().pills[id], undefined);
  assert.equal(f.ctx.opcNoteEditor.pending().includes(key), false);
});
