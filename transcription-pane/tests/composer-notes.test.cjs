const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settle } = require('./dictation-scopes-fixture.cjs');

const key = 'item:claude:sess1@composer-note';
const input = (f, text) => { const box = f.q('textarea'); box.value = text; box.fire('input'); };
function note(f, extra = {}) {
  const saved = [], captures = [], after = [];
  assert.equal(f.ctx.opcNoteEditor.open({ title: 'Fixture note', key, text: 'Original saved base.',
    context: { item: key }, message: { text: 'The source message.' },
    save: async (text, capture) => { saved.push(text); captures.push(capture); return { ok: true }; },
    afterSave: result => after.push(result), ...extra }), true);
  return { c: f.ctx.opcComposer.get(), saved, captures, after };
}
const pill = (c, box = 'note:' + key) => c.state().pills[c.state().shown[box]];
const snapshotPill = (f, id) => JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot.pills.find(p => p.id === id);
const passage = text => text.match(/<transcription>\n([\s\S]*?)\n<\/transcription>/)?.[1] || '';

for (const [name, noteKey, context] of [
  ['message', key, { item: key }],
  ['tool call', 'item:claude:sess1@call', { item: 'item:claude:sess1@call', call: true }],
  ['Programs session', 'session:claude:sess1', { session: 'session:claude:sess1', title: 'Fixture session' }],
  ['saved view', 'view:node:ap:FIXTURE', { view: { title: 'Fixture view', renders: [] } }],
  ['Recent root', 'recent-root:node:ap:FIXTURE', { view: { title: 'Fixture root', renders: [] } }],
]) {
  test('the ' + name + ' note uses one core pill and its captured base, closes at Save, then acknowledges in the background', async () => {
    let acknowledge;
    const calls = [], after = [], f = page(), n = note(f, { key: noteKey, context,
      save: (text, capture) => { calls.push({ text, capture }); return new Promise(resolve => { acknowledge = resolve; }); },
      afterSave: result => after.push(result) });
    input(f, 'Exact new note words.');
    const p = pill(n.c, 'note:' + noteKey);
    assert.equal(snapshotPill(f, p.id).text, 'Exact new note words.');
    assert.equal(snapshotPill(f, p.id).meta.base, 'Original saved base.');
    assert.equal(n.c.state().order['note:' + noteKey].length, 1);
    f.q('.opc-note-save').click();
    assert.equal(f.ctx.opcNoteEditor.isOpen(), false, 'Save closes without waiting for a response');
    assert.deepEqual(Array.from(f.ctx.opcNoteEditor.pending()), [noteKey]);
    await settle();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].text, 'Exact new note words.');
    assert.equal(calls[0].capture.base, 'Original saved base.');
    assert.equal(calls[0].capture.operationId, n.c.state().pills[p.id].sendId);
    assert.equal(calls[0].capture.retry, false);
    assert.equal(after.length, 0);
    assert.equal(f.ctx.opcNoteEditor.status(noteKey), 'pending');
    acknowledge({ ok: true }); await n.c.settled();
    assert.equal(n.c.state().pills[p.id], undefined);
    assert.equal(after.length, 1);
    assert.equal(f.ctx.opcNoteEditor.status(noteKey), 'done');
    assert.equal([...Array(f.ctx.localStorage.length)].map((_, i) => f.ctx.localStorage.key(i)).some(k => k.startsWith('opc_note_draft_v1:')), false);
  });
}

test('a failed note Save retains the original base and id through reload; explicit Save retries only that operation', async () => {
  const store = new Map(), calls = [];
  const first = page({ storage: store }), a = note(first, { save: async (text, capture) => { calls.push(capture); throw new TypeError('lost reply'); } });
  input(first, 'Uncertain note words.'); const p = pill(a.c);
  first.q('.opc-note-save').click(); await a.c.settled();
  assert.equal(a.c.state().pills[p.id].phase, 'failed');
  assert.equal(snapshotPill(first, p.id).text, 'Uncertain note words.');
  assert.equal(first.ctx.opcNoteEditor.status(key), 'failed');
  await a.c.destroy();
  const next = page({ storage: store }), b = note(next, { text: 'A later server base.', save: async (text, capture) => { calls.push(capture); return true; } });
  assert.equal(next.q('textarea').value, 'Uncertain note words.');
  assert.equal(b.c.state().pills[p.id].sendId, calls[0].operationId);
  assert.equal(calls.length, 1, 'reload starts no Save');
  next.q('.opc-note-save').click(); await b.c.settled();
  assert.equal(calls[1].operationId, calls[0].operationId);
  assert.equal(calls[1].retry, true);
  assert.equal(calls[1].base, 'Original saved base.');
  assert.equal(b.c.state().pills[p.id], undefined);
});

test('a note acknowledgement never closes a reopened window or clears its later words', async () => {
  let acknowledge;
  const f = page(), a = note(f, { save: () => new Promise(resolve => { acknowledge = resolve; }) });
  input(f, 'First submission.'); const original = pill(a.c).id;
  f.q('.opc-note-save').click(); await settle();
  note(f); input(f, 'Later note words.'); const later = pill(a.c).id, box = f.q('textarea');
  assert.notEqual(later, original);
  acknowledge({ ok: true }); await a.c.settled();
  assert.equal(f.ctx.opcNoteEditor.isOpen(), true);
  assert.equal(f.q('textarea'), box); assert.equal(box.value, 'Later note words.');
  assert.equal(snapshotPill(f, later).text, 'Later note words.');
});

test('note Refine uses its own context and unchanged defaults, with selection Undo in the one snapshot', async () => {
  const f = page({ refineText: 'Clean selection.' }), n = note(f);
  input(f, 'Before.\nSelected raw words.\nAfter.');
  f.q('textarea').setSelectionRange(8, 27); f.q('textarea').fire('select'); f.q('.opc-note-refine').click(); await n.c.settled();
  assert.equal(f.q('textarea').value, 'Before.\nClean selection.\nAfter.');
  assert.equal(f.bodies('refine').length, 1); assert.equal(f.bodies('structure').length, 0, 'background structure is deferred');
  const request = f.ctx.opcNoteEditor.request();
  assert.ok(request.user.includes('Selected raw words.'));
  assert.ok(request.user.includes('The keyboard button'));
  const p = pill(n.c); assert.equal(p.undo, 'Before.\nSelected raw words.\nAfter.');
  assert.equal(snapshotPill(f, p.id).undo, p.undo);
  f.q('.opc-note-undo').click(); assert.equal(f.q('textarea').value, p.undo);
});

test('changed note words drop a late Refine result rather than parking a second copy', async () => {
  let finish;
  const f = page({ beforeRefine: () => new Promise(resolve => { finish = resolve; }) }), n = note(f);
  input(f, 'Words before Refine.'); f.q('.opc-note-refine').click(); await settle();
  input(f, 'Later typed words.'); finish(); await n.c.settled();
  assert.equal(f.q('textarea').value, 'Later typed words.');
  assert.equal(snapshotPill(f, pill(n.c).id).text, 'Later typed words.');
  assert.equal('parked' in pill(n.c), false); assert.equal(n.saved.length, 0);
});

test('RA&S closes at admission and waits for actual Refine before the note saver acknowledges', async () => {
  let finish;
  const f = page({ beforeRefine: () => new Promise(resolve => { finish = resolve; }), refineText: 'Clean saved words.' }), n = note(f);
  input(f, 'Raw note words.');
  f.q('.opc-note-ras-refine').click(); assert.equal(f.ctx.opcNoteEditor.isOpen(), false);
  await settle(); assert.equal(n.saved.length, 0); assert.equal(f.ctx.opcNoteEditor.status(key), 'pending');
  finish(); await n.c.settled();
  assert.deepEqual(n.saved, ['Clean saved words.']);
  assert.equal(n.after.length, 1);
});

test('failed RA&S keeps raw words and base and never calls Save', async () => {
  const f = page({ beforeRefine: () => { throw Object.assign(new Error('provider refused'), { status: 400 }); } }), n = note(f);
  input(f, 'Keep this raw note.'); const id = pill(n.c).id;
  f.q('.opc-note-ras-refine').click(); await n.c.settled();
  assert.equal(n.saved.length, 0); assert.equal(n.c.state().pills[id].text, 'Keep this raw note.');
  assert.equal(snapshotPill(f, id).meta.base, 'Original saved base.');
  assert.equal(f.ctx.opcNoteEditor.status(key), 'failed');
  assert.ok(f.state.notices.some(n => n.text.includes('provider refused')));
});

test('the note uses the page microphone, exact doubt cleanup and final structure before Save, not its own lane', async () => {
  const f = page({ refineText: passage }), n = note(f);
  input(f, 'Typed note.');
  f.replyDictation('Dictated raw words.', [{ word: 'raw', score: 0.1 }]);
  n.c.record(); await n.c.settled(); f.talk(); n.c.pause(); await n.c.settled();
  assert.ok(f.q('textarea').value.includes('Dictated raw words.'));
  assert.equal(f.bodies('refine').length, 1);
  assert.equal(f.bodies('structure').length, 0);
  n.c.finish({ send: true }); await n.c.settled();
  assert.equal(f.bodies('structure').length, 1);
  assert.equal(n.saved.length, 1); assert.ok(n.saved[0].includes('Typed note.'));
  assert.equal(f.state.gum, 1);
});

test('Close preserves note words in the shared snapshot and old draft keys are neither imported nor changed', () => {
  const old = '{"old":"not imported"}', store = new Map([['opc_note_draft_v1:legacy', old]]), f = page({ storage: store }), n = note(f);
  input(f, 'Words kept on Close.'); const id = pill(n.c).id;
  f.q('.opc-note-close').click(); note(f, { text: 'Fetched server text.' });
  assert.equal(f.q('textarea').value, 'Words kept on Close.');
  assert.equal(pill(n.c).id, id);
  assert.equal(f.ctx.localStorage.getItem('opc_note_draft_v1:legacy'), old);
  assert.equal(f.q('.opc-note-recovery'), null);
  assert.equal(f.q('.opc-note-versions-btn'), null);
});
