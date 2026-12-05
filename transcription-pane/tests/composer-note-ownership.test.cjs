const test = require('node:test');
const assert = require('node:assert/strict');
const {page} = require('./dictation-scopes-fixture.cjs');

test('a note first opened in a non-owning tab shows saved words without a pill or write, then explicit Take back opens it on the latest core', async () => {
  const store = new Map(), a = page({storage: store}), c = a.ctx.opcComposer.get();
  const b = page({storage: store}), owner = b.ctx.opcComposer.get();
  owner.type(owner.state().shown.main, 'The other tab has independent main words.');
  const before = store.get('pane_composer_v1'), saves = [], key = 'item:first-open-after-other-tab';
  assert.doesNotThrow(() => assert.equal(a.ctx.opcNoteEditor.open({
    title: 'Read the saved note', key, text: 'Exact saved note.\n ',
    save: (text, capture) => { saves.push({text, capture}); return true; },
  }), true));
  assert.equal(c.state().owner, false);
  assert.equal(c.state().boxes['note:' + key], undefined);
  assert.equal(a.q('.opc-note-text').value, 'Exact saved note.\n ');
  assert.equal(a.q('.opc-note-text').readOnly, true);
  assert.equal(a.q('.opc-composer-take-back').hidden, false);
  assert.equal(store.get('pane_composer_v1'), before, 'Reading cannot claim or publish words');
  assert.equal(saves.length, 0);
  a.q('.opc-composer-take-back').click();
  assert.equal(c.state().owner, true);
  assert.equal(a.ctx.opcNoteEditor.isOpen(), true);
  assert.equal(a.q('.opc-note-text').value, 'Exact saved note.\n ');
  assert.equal(a.q('.opc-note-text').readOnly, false);
  const p = c.state().pills[c.state().shown['note:' + key]];
  assert.equal(p.meta.base, 'Exact saved note.\n ');
  assert.equal(c.state().pills[c.state().shown.main].text, 'The other tab has independent main words.');
  a.q('.opc-note-text').value = 'Now explicitly edited here.';
  a.q('.opc-note-text').fire('input');
  a.q('.opc-note-save').click(); await c.settled();
  assert.equal(saves.length, 1);
  assert.equal(saves[0].text, 'Now explicitly edited here.');
  assert.equal(saves[0].capture.base, 'Exact saved note.\n ');
});

test('Close on a previously unseen note in a non-owning tab does not claim ownership or write another words store', () => {
  const store = new Map(), a = page({storage: store}), c = a.ctx.opcComposer.get();
  const b = page({storage: store}); b.ctx.opcComposer.get();
  const before = [...store];
  assert.doesNotThrow(() => a.ctx.opcNoteEditor.open({
    title: 'Read only without claiming', key: 'session:unseen', text: 'The saved server words.', save: () => true,
  }));
  a.ctx.opcNoteEditor.close();
  assert.equal(a.ctx.opcNoteEditor.isOpen(), false);
  assert.equal(c.state().owner, false);
  assert.deepEqual([...store], before);
});

test('Take back on an already known note reads the latest owning tab words and keeps their original base', () => {
  const store = new Map(), a = page({storage: store}), key = 'session:shared-known-note';
  const open = f => f.ctx.opcNoteEditor.open({title: 'Known note', key, text: 'Saved original base.', save: () => true});
  open(a); a.ctx.opcNoteEditor.close();
  const b = page({storage: store}); open(b);
  b.q('.opc-note-text').value = 'Latest exact owning tab words.\n ';
  b.q('.opc-note-text').fire('input');
  open(a);
  assert.equal(a.q('.opc-note-text').readOnly, true);
  a.q('.opc-composer-take-back').click();
  const c = a.ctx.opcComposer.get(), p = c.state().pills[c.state().shown['note:' + key]];
  assert.equal(a.q('.opc-note-text').value, 'Latest exact owning tab words.\n ');
  assert.equal(p.meta.base, 'Saved original base.');
  assert.equal(a.q('.opc-note-text').readOnly, false);
});
