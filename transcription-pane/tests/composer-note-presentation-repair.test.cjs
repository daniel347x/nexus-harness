const test = require('node:test');
const assert = require('node:assert/strict');
const {page, settle} = require('./dictation-scopes-fixture.cjs');

test('the note writer picker keeps its completed block count and outcome while the core awaits selection', async () => {
  const f = page({writerText: '<<<NOTE-BLOCK>>>\nFirst block.\n<<<NOTE-BLOCK>>>\nSecond block.\n<<<NOTE-BLOCK>>>\nThird block.'});
  const E = f.ctx.opcNoteEditor, c = f.ctx.opcComposer.get();
  E.open({title: 'Writer note', key: 'item:composer-picker', text: '',
    context: {item: 'item:composer-picker'}, save: async () => true});
  f.q('.opc-note-write').click();
  await settle(10);
  assert.ok(f.q('.opc-note-picker'));
  assert.equal(f.document.body.querySelectorAll('.opc-note-block').length, 3);
  assert.equal(f.q('.opc-note-picker-ok').textContent, 'OK · 0 of 3');
  assert.match(f.q('.opc-note-status').textContent, /^Claude wrote 3 short blocks in \d+ s /);
  assert.match(f.q('.opc-note-picker-head').textContent, /^Claude wrote 3 short blocks in \d+ s /);
  assert.equal(f.q('.opc-note-delete').disabled, true);
  // A later core publication must not replace the picker outcome with a
  // generic still-running write status either.
  c.annotate(c.state().shown['note:item:composer-picker'], {fixtureObservation: true});
  assert.match(f.q('.opc-note-status').textContent, /^Claude wrote 3 short blocks in \d+ s /);
  f.q('.opc-note-picker-cancel').click(); await c.settled(); E.close(); await c.destroy();
});
