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

test('an empty note Save uses the same captured base and acknowledged saver without a second words owner', async () => {
  const f = page(), n = note(f);
  input(f, ''); const id = pill(n.c).id;
  f.q('.opc-note-save').click(); assert.equal(f.ctx.opcNoteEditor.isOpen(), false);
  await n.c.settled();
  assert.deepEqual(n.saved, ['']); assert.equal(n.captures[0].base, 'Original saved base.');
  assert.equal(n.c.state().pills[id], undefined);
});

test('the ordinary note writer waits for checked blocks in the core slot and publishes one sealed result with Undo', async () => {
  const blocks = ["**Topic summary:**\nFirst topic.", "**Dan's words:**\nHis own words."];
  const f = page({ writerText: blocks.join('\n<<<NOTE-BLOCK>>>\n') }), n = note(f);
  input(f, 'Existing note instruction.'); const id = pill(n.c).id;
  f.q('.opc-note-write-full').click(); await settle();
  assert.equal(f.ctx.opcNoteEditor.isOpen(), true);
  assert.equal(pill(n.c).id, id); assert.equal(pill(n.c).phase, 'waiting');
  assert.equal(f.q('textarea').readOnly, true); assert.equal(n.saved.length, 0);
  const rows = f.q('.opc-note-picker-list').children;
  rows[1].querySelector('input').checked = true; f.q('.opc-note-picker-ok').click();
  await n.c.settled();
  const envelope = f.ctx.opcNoteEditor.noteParts.envelope(pill(n.c).text);
  assert.equal(envelope.body, blocks[1]); assert.equal(pill(n.c).undo, 'Existing note instruction.');
  assert.equal(snapshotPill(f, id).text, pill(n.c).text);
  assert.equal(n.c.state().order['note:' + key].length, 1);
  f.q('.opc-note-undo').click(); assert.equal(f.q('textarea').value, 'Existing note instruction.');
});

test('Full then Save closes at admission, keeps every writer block and acknowledges only the existing note saver', async () => {
  let complete, acknowledge;
  const blocks = ['**Topic summary:**\nFirst.', '**Topic summary:**\nSecond.'];
  const saved = [], f = page({ writerText: blocks.join('\n<<<NOTE-BLOCK>>>\n'), beforeWriter: () => new Promise(resolve => { complete = resolve; }) });
  const n = note(f, { save: (text, capture) => {
    saved.push({ text, capture }); return new Promise(resolve => { acknowledge = resolve; });
  } });
  input(f, 'Writer source.'); const id = pill(n.c).id;
  f.q('.opc-note-ras-write-full').click(); assert.equal(f.ctx.opcNoteEditor.isOpen(), false);
  await settle(); assert.equal(saved.length, 0); assert.equal(f.ctx.opcNoteEditor.status(key), 'pending');
  complete(); await settle();
  assert.equal(saved[0].capture.base, 'Original saved base.');
  assert.equal(snapshotPill(f, id).undo, 'Writer source.');
  assert.equal(f.ctx.opcNoteEditor.noteParts.envelope(saved[0].text).body, blocks.join('\n\n---\n\n'));
  assert.equal(n.after.length, 0);
  acknowledge(true); await n.c.settled();
  assert.equal(n.c.state().pills[id], undefined);
  assert.equal(n.after.length, 1); assert.equal(f.state.sends.length, 0);
});

test('note writer Cancel keeps source words with no Save and ignores a late provider result', async () => {
  let complete;
  const f = page({ beforeWriter: () => new Promise(resolve => { complete = resolve; }) }), n = note(f);
  input(f, 'Keep this writer source.'); f.q('.opc-note-write').click(); await settle();
  f.q('.opc-note-write').click(); complete(); await n.c.settled();
  assert.equal(pill(n.c).text, 'Keep this writer source.');
  assert.equal(n.saved.length, 0); assert.equal(f.q('.opc-note-picker'), null);
});

test('ordinary writer followed by Finish and Save uses live through state, even after its picker is visible', async () => {
  const f = page(), n = note(f);
  input(f, 'Writer hint.');
  f.q('.opc-note-write-full').click(); await settle();
  assert.ok(f.q('.opc-note-picker'));
  n.c.record(); await settle(); n.c.finish({ send: true }); await n.c.settled();
  assert.equal(f.ctx.opcNoteEditor.isOpen(), false);
  assert.equal(n.saved.length, 1); assert.ok(n.saved[0].includes('The keyboard'));
  assert.equal(f.bodies('structure').length, 1);
});

test('Cancel discards changed note words into the one Restore slot without a question; Close keeps them', () => {
  const f = page(), n = note(f); let questions = 0;
  f.ctx.confirm = () => { questions++; return true; };
  input(f, 'Abandoned note words.'); const id = pill(n.c).id;
  f.q('.opc-note-cancel').click();
  assert.equal(questions, 0); assert.equal(n.c.state().bin, id);
  note(f); assert.equal(f.q('textarea').value, 'Original saved base.');
  n.c.restore(); assert.equal(f.q('textarea').value, 'Abandoned note words.');
  f.q('.opc-note-close').click(); note(f);
  assert.equal(f.q('textarea').value, 'Abandoned note words.');
});

test('a no-op Cancel never displaces the existing Restore pill', () => {
  const f = page(), n = note(f);
  const main = n.c.state().shown.main; n.c.type(main, 'A real deleted main pill.');
  n.c.dispatch({ type: 'delete', pill: main, confirmed: true });
  f.q('.opc-note-cancel').click();
  assert.equal(n.c.state().bin, main);
  assert.equal(n.c.state().pills[main].text, 'A real deleted main pill.');
});

test('same-text reopen keeps its own base and window after an earlier acknowledgement, and a later Save forwards the route outcome', async () => {
  let acknowledge;
  const calls = [], after = [], f = page(), n = note(f, { save: (text, capture) => {
    calls.push({ text, capture }); return new Promise(resolve => { acknowledge = resolve; });
  } });
  input(f, 'First saved words.'); const first = pill(n.c).id;
  f.q('.opc-note-save').click(); await settle();
  note(f, { text: 'Original saved base.', save: async (text, capture) => {
    calls.push({ text, capture });
    return { ok: true, outcome: 'keptBoth', current: text, keptVersionId: 'displaced-first', snapshotRevision: 'revision-2' };
  }, afterSave: result => after.push(result) });
  input(f, 'First saved words.'); const later = pill(n.c).id, box = f.q('textarea');
  acknowledge({ ok: true }); await n.c.settled();
  assert.equal(n.c.state().pills[first], undefined);
  assert.equal(f.q('textarea'), box); assert.equal(box.value, 'First saved words.');
  assert.equal(snapshotPill(f, later).meta.base, 'Original saved base.', 'the older ACK never mutates this pill’s own base');
  input(f, 'A later overlapping edit.'); f.q('.opc-note-save').click(); await n.c.settled();
  assert.equal(calls[1].capture.base, 'Original saved base.');
  assert.equal(calls[1].text, 'A later overlapping edit.');
  assert.equal(after[0].outcome, 'keptBoth');
  assert.equal(after[0].keptVersionId, 'displaced-first');
  // The companion real Handler test N2-overlap checks that this exact stale-base
  // grammar preserves the earlier canonical text as a displaced version.
});

test('an older note acknowledgement never clears a different-key editor or its new snapshot words', async () => {
  let acknowledge;
  const f = page(), n = note(f, { save: () => new Promise(resolve => { acknowledge = resolve; }) });
  input(f, 'First key.'); f.q('.opc-note-save').click(); await settle();
  const second = key + '-second'; note(f, { key: second }); input(f, 'Second key words.'); const box = f.q('textarea'), id = pill(n.c, 'note:' + second).id;
  acknowledge(true); await n.c.settled();
  assert.equal(f.q('textarea'), box); assert.equal(box.value, 'Second key words.');
  assert.equal(snapshotPill(f, id).text, 'Second key words.');
});

test('later note submission waits for the earlier ACK and uses a different id without losing either text', async () => {
  let acknowledge;
  const calls = [], f = page(), n = note(f, { save: (text, capture) => {
    calls.push(capture); return new Promise(resolve => { acknowledge = resolve; });
  } });
  input(f, 'First submission.'); const first = pill(n.c).id; f.q('.opc-note-save').click(); await settle();
  note(f, { save: async (text, capture) => { calls.push(capture); return true; } });
  input(f, 'Second submission.'); const second = pill(n.c).id; f.q('.opc-note-save').click(); await settle();
  assert.equal(calls.length, 1); assert.equal(n.c.state().pills[second].phase, 'waiting');
  acknowledge(true); await n.c.settled();
  assert.equal(calls.length, 2); assert.notEqual(calls[0].operationId, calls[1].operationId);
  assert.equal(calls[0].text, 'First submission.'); assert.equal(calls[1].text, 'Second submission.');
  assert.equal(n.c.state().pills[first], undefined); assert.equal(n.c.state().pills[second], undefined);
});

test('leaving again after later edits keeps them when an earlier note acknowledgement arrives', async () => {
  let acknowledge;
  const f = page(), n = note(f, { save: () => new Promise(resolve => { acknowledge = resolve; }) });
  input(f, 'Older submission.'); f.q('.opc-note-save').click(); await settle();
  note(f); input(f, 'Later closed words.'); const id = pill(n.c).id; f.ctx.opcNoteEditor.close();
  acknowledge(true); await n.c.settled();
  assert.equal(snapshotPill(f, id).text, 'Later closed words.');
  note(f); assert.equal(f.q('textarea').value, 'Later closed words.');
});

test('after an acknowledged Save and reload a note without unsent pills uses the freshly fetched base', async () => {
  const storage = new Map(), first = page({ storage }), n = note(first);
  input(first, 'Acknowledged text.'); first.q('.opc-note-save').click(); await n.c.settled(); await n.c.destroy();
  const next = page({ storage }), m = note(next, { text: 'Fresh fetched note.' });
  assert.equal(next.q('textarea').value, 'Fresh fetched note.');
  next.q('.opc-note-save').click(); await m.c.settled();
  assert.equal(m.captures[0].base, 'Fresh fetched note.');
});

test('changed words after a failed Save mint a new id but keep the original captured base', async () => {
  const calls = [], f = page(), n = note(f, { save: async (text, capture) => { calls.push(capture); return false; } });
  input(f, 'Uncertain original.'); f.q('.opc-note-save').click(); await n.c.settled();
  note(f, { text: 'Newer server text.', save: async (text, capture) => { calls.push(capture); return true; } });
  input(f, 'Changed retry text.'); f.q('.opc-note-save').click(); await n.c.settled();
  assert.notEqual(calls[1].operationId, calls[0].operationId);
  assert.equal(calls[1].base, 'Original saved base.'); assert.equal(calls[1].retry, false);
});

test('an earlier failed Save stays selectable without losing the fresh note’s later words', async () => {
  let rejectSave;
  const f = page(), n = note(f, { save: () => new Promise((resolve, reject) => { rejectSave = reject; }) });
  input(f, 'Earlier failed words.'); const first = pill(n.c).id; f.q('.opc-note-save').click(); await settle();
  note(f); input(f, 'Later note words.'); const later = pill(n.c).id;
  rejectSave(new Error('save refused')); await n.c.settled();
  const choices = f.q('.opc-note-retained').children;
  assert.equal(choices.length, 2); assert.equal(f.q('.opc-note-retained').hidden, false);
  choices.find(b => b.dataset.pill === first).click();
  assert.equal(f.q('textarea').value, 'Earlier failed words.');
  assert.equal(snapshotPill(f, later).text, 'Later note words.');
  choices.find(b => b.dataset.pill === later).click();
  assert.equal(f.q('textarea').value, 'Later note words.');
});

test('one tab owns note words and explicit Take back reads the latest snapshot, never an old merge', () => {
  const storage = new Map(), first = page({ storage }), n = note(first);
  input(first, 'First tab words.');
  const second = page({ storage }), m = note(second); input(second, 'Second tab current words.');
  input(first, 'A stale edit that must not replace the owner.');
  assert.equal(n.c.state().owner, false); assert.equal(first.q('textarea').readOnly, true);
  first.q('.opc-composer-take-back').click();
  assert.equal(first.q('textarea').value, 'Second tab current words.');
  assert.equal(n.c.state().owner, true);
  assert.equal(m.c.state().owner, true, 'the other tab discovers the new claim on its next ordinary action');
});

test('snapshot failure never gates note RA&S and later recovery persists its one Undo without another store', async () => {
  const f = page({ refineText: 'Refined in memory.' }), n = note(f);
  input(f, 'Raw words before storage fails.');
  const write = f.ctx.localStorage.setItem; f.ctx.localStorage.setItem = () => { throw new Error('fixture quota'); };
  const raw = f.ctx.localStorage.getItem('pane_composer_v1');
  f.q('.opc-note-ras-refine').click(); assert.equal(f.ctx.opcNoteEditor.isOpen(), false);
  await n.c.settled();
  assert.deepEqual(n.saved, ['Refined in memory.']); assert.equal(f.ctx.localStorage.getItem('pane_composer_v1'), raw);
  f.ctx.localStorage.setItem = write;
  note(f); input(f, 'Later saved in the one snapshot.');
  assert.equal(snapshotPill(f, pill(n.c).id).text, 'Later saved in the one snapshot.');
});

for (const sheet of [false, true]) for (const received of [false, true]) {
  test('Save closes immediately and a failed ' + (sheet ? 'phone' : 'desktop') + ' Save keeps exact words through reload · received ' + received, async () => {
    const storage = new Map(), f = page({ storage });
    f.ctx.opcNoteEditor.configure({ sheet });
    const n = note(f, { save: async () => { throw Object.assign(new Error('not confirmed'), { received }); } });
    input(f, 'Words kept after immediate close.'); const id = pill(n.c).id;
    f.q('.opc-note-save').click(); assert.equal(f.ctx.opcNoteEditor.isOpen(), false);
    await n.c.settled(); assert.equal(snapshotPill(f, id).text, 'Words kept after immediate close.');
    await n.c.destroy();
    const next = page({ storage }); next.ctx.opcNoteEditor.configure({ sheet }); const m = note(next);
    assert.equal(next.q('textarea').value, 'Words kept after immediate close.');
    next.q('.opc-note-save').click(); await m.c.settled(); assert.equal(m.c.state().pills[id], undefined);
  });
}

test('confirmed Delete saves empty only after one question, retains pre-delete words in Undo on failure, and retries the id after reload', async () => {
  const storage = new Map(), calls = [], f = page({ storage }); let questions = 0;
  f.ctx.confirm = () => { questions++; return true; };
  const n = note(f, { save: async (text, capture) => { calls.push(capture); throw new Error('delete not confirmed'); } });
  input(f, 'Edits before Delete.'); const id = pill(n.c).id;
  f.q('.opc-note-delete').click(); assert.equal(f.ctx.opcNoteEditor.isOpen(), false);
  await n.c.settled();
  assert.equal(questions, 1); assert.equal(calls[0].text, ''); assert.equal(calls[0].base, 'Original saved base.');
  assert.equal(snapshotPill(f, id).text, ''); assert.equal(snapshotPill(f, id).undo, 'Edits before Delete.');
  await n.c.destroy();
  const next = page({ storage }), m = note(next, { save: async (text, capture) => { calls.push(capture); return true; } });
  assert.equal(pill(m.c).undo, 'Edits before Delete.');
  next.q('.opc-note-save').click(); await m.c.settled();
  assert.equal(calls[1].text, ''); assert.equal(calls[1].operationId, calls[0].operationId);
  assert.equal(calls[1].retry, true); assert.equal(m.c.state().pills[id], undefined);
});

test('declining Delete leaves note edits and id unchanged, and Undo of a failed Delete restores the exact words with a fresh identity', async () => {
  const f = page(), n = note(f, { save: async () => false });
  input(f, 'Words before empty Delete.'); const id = pill(n.c).id;
  f.ctx.confirm = () => false; f.q('.opc-note-delete').click();
  assert.equal(f.ctx.opcNoteEditor.isOpen(), true); assert.equal(pill(n.c).text, 'Words before empty Delete.');
  assert.equal(pill(n.c).sendId, null);
  f.ctx.confirm = () => true; f.q('.opc-note-delete').click(); await n.c.settled();
  const deletedId = n.c.state().pills[id].sendId;
  note(f, { save: async () => false }); f.q('.opc-note-undo').click();
  assert.equal(f.q('textarea').value, 'Words before empty Delete.'); assert.equal(pill(n.c).sendId, null);
  f.q('.opc-note-save').click(); await n.c.settled();
  assert.notEqual(n.c.state().pills[id].sendId, deletedId);
});

test('Close during a note recording cuts and cleans into the real core pill with no Save or background structure', async () => {
  const f = page({ refineText: passage }), n = note(f);
  input(f, 'Typed prefix.'); const id = pill(n.c).id;
  f.replyDictation('Words spoken before Close.'); n.c.record(); await n.c.settled(); f.talk();
  f.ctx.opcNoteEditor.close(); await n.c.settled();
  assert.equal(f.ctx.opcNoteEditor.text(), null);
  assert.equal(n.c.state().pills[id].text, 'Typed prefix.\n\nWords spoken before Close.');
  assert.equal(snapshotPill(f, id).text, n.c.state().pills[id].text);
  assert.equal(f.bodies('structure').length, 0); assert.equal(n.saved.length, 0);
  note(f); assert.equal(f.q('textarea').value, 'Typed prefix.\n\nWords spoken before Close.');
});

test('the ordinary writer releases its provider screen hold before waiting for the checked-block picker', async () => {
  let holds = 0, releases = 0;
  const f = page(), n = note(f);
  f.ctx.opcNoteEditor.configure({ awake: () => { holds++; return () => { releases++; }; } });
  f.q('.opc-note-write').click(); await settle();
  assert.ok(f.q('.opc-note-picker'));
  assert.equal(holds, 1); assert.equal(releases, 1);
  f.q('.opc-note-picker-ok').click(); await n.c.settled();
  assert.equal(releases, 1);
});

test('opening a failed note clears its row mark immediately without altering its kept core words or base', async () => {
  const f = page(), n = note(f, { save: async () => false });
  input(f, 'Kept failed note words.'); const id = pill(n.c).id;
  f.q('.opc-note-save').click(); await n.c.settled();
  assert.equal(f.ctx.opcNoteEditor.status(key), 'failed');
  note(f, { text: 'Newer fetched note.' });
  assert.equal(f.ctx.opcNoteEditor.status(key), '');
  assert.equal(pill(n.c).id, id); assert.equal(pill(n.c).text, 'Kept failed note words.');
  assert.equal(pill(n.c).meta.base, 'Original saved base.');
});

test('a session with no messages retains the precise empty-history writer reason and sends no writer request', async () => {
  const f = page({ history: '' }), n = note(f, { key: 'session:claude:empty-fixture', context: { session: 'session:claude:empty-fixture' } });
  f.q('.opc-note-write').click(); await n.c.settled();
  assert.equal(f.state.writers.length, 0);
  assert.ok(f.q('.opc-note-status').textContent.includes('its conversation has no messages yet'));
});

test('a keyless through writer uses the same core without inventing a row key or pending sidebar entry', async () => {
  let finish;
  const calls = [], f = page({ beforeWriter: () => new Promise(resolve => { finish = resolve; }) });
  const n = note(f, { key: null }); f.ctx.opcNoteEditor.subscribe((...args) => calls.push(args));
  f.q('.opc-note-ras-write-full').click(); await settle();
  assert.equal(f.ctx.opcNoteEditor.isOpen(), false);
  assert.deepEqual(Array.from(f.ctx.opcNoteEditor.pending()), []); assert.deepEqual(calls, []);
  finish(); await n.c.settled(); assert.equal(n.saved.length, 1); assert.deepEqual(calls, []);
});

test('hidden and detached Delete controls cannot ask another question or issue another Save', async () => {
  let questions = 0;
  const f = page(), n = note(f, { text: '' }); f.ctx.confirm = () => { questions++; return true; };
  const hidden = f.q('.opc-note-delete'); hidden.click(); assert.equal(questions, 0);
  const saves = []; note(f, { save: async text => { saves.push(text); return true; } }); input(f, 'Delete once.'); const button = f.q('.opc-note-delete');
  button.click(); button.click(); await n.c.settled();
  assert.equal(questions, 1); assert.deepEqual(saves, ['']);
});

test('Note Editor microphone tooltip suffixes ElevenLabs Scribe once from remembered base title, never by word matching', () => {
  const f = page(), n = note(f, { title: 'ElevenLabs notes' });
  const mic = f.q('.opc-dictation-mic');
  const baseTitle = n.c.recorderLine();
  assert.ok(baseTitle.includes('ElevenLabs'), 'base title itself mentions ElevenLabs');
  assert.equal(mic.title, baseTitle + ' · ElevenLabs Scribe');
  input(f, 'trigger repaint');
  assert.equal(mic.title, baseTitle + ' · ElevenLabs Scribe');
  input(f, 'trigger repaint 2');
  assert.equal(mic.title, baseTitle + ' · ElevenLabs Scribe');
});
