// 🎙 The real note and Reply dictation mounts (note-editor.js microphone/refine/close, reply.js microphone/refine/close),
// offline: the shared adapter on the actual modules, one dictated chunk appended below the draft and refined as exactly that
// region with the Scribe doubt block; echoed ⟦ ⟧ markers removed; Finish as the final structure pass with no Save or Send;
// ordinary typed Refines carrying no doubt block; a Close that lets queued chunks keep landing and refining into the detached
// note (and the stored Reply), with reopening showing the words. Only the fake page, fake audio and inert provider are test
// fixture; no production behavior is substituted.
const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settle } = require('./dictation-scopes-fixture.cjs');

const CHUNK = 'The dictation words are here.';
const DOUBT = [{ start: 4, end: 13, text: 'dictation' }];
const CLEAN = 'The cleaned ⟦dictation⟧ words are here.';   // the provider echoes the doubt marks despite the prompt
const UNMARKED = 'The cleaned dictation words are here.';
const HEADING = [{ op: 'heading', find: UNMARKED, replace: '## The dictated part\n\n' + UNMARKED }];
// The real block is the shortest <transcription>…</transcription> pair: the prompt mentions the tags around it too.
const transcriptionOf = text => {
  let best = null;
  for (const m of text.matchAll(/<transcription>/g)) {
    const to = text.indexOf('</transcription>', m.index);
    if (to < 0) continue;
    const span = to - m.index, value = text.slice(m.index + '<transcription>'.length, to).trim();
    if (!best || span < best.span) best = { span, value };
  }
  return best ? best.value : null;
};

function openNote(f, { key = 'item:claude:sess1@m1', text = '', context } = {}) {
  assert.equal(f.ctx.opcNoteEditor.open({ title: 'Note', key, text, context: context ?? { item: key }, message: { text: 'The message.' },
    save: async saved => { f.state.saved.push(saved); return { ok: true }; } }), true);
  return f.q('textarea');
}
// The block writer's one pill, then his words in it (box-structure.test.cjs's route through the real Reply view).
async function openReplyPill(f) {
  const key = 'item:claude:sess1@m2';
  assert.equal(f.ctx.opcReply.open({ star: { key, ref: null }, who: 'assistant', text: 'The keyboard button stays big while idle.' }), true);
  f.q('.opc-note-save').click(); await settle();
  const box = f.q('textarea'), r = f.ctx.opcReply.reply(key);
  assert.equal(r.pills.length, 1, 'one pill');
  box.value = 'Pill words before.'; for (const fn of box.listeners.input || []) fn({ target: box });
  assert.equal(r.pills[0].text, 'Pill words before.');
  return { box, key };
}
async function dictatePause(f) {
  await f.tap('.opc-dictation-mic');            // start
  f.talk();                                      // one second of audio
  await f.tap('.opc-dictation-mic');            // ⏸: the chunk goes now
}

test('note: a dictated chunk appends and refines as exactly its region with the Scribe doubt, removes echoed marks, and Finish runs the final structure pass with no Save', async () => {
  const f = page({ refineText: CLEAN, structureOps: HEADING });
  const box = openNote(f, { text: 'Existing note words.' });
  f.replyDictation(CHUNK, DOUBT);
  await dictatePause(f);
  await settle();
  assert.equal(box.value, 'Existing note words.\n\n' + UNMARKED, 'the chunk landed below a blank line and its Refine replaced only that region');
  assert.doesNotMatch(box.value, /[⟦⟧]/, 'the doubt marks the provider echoed are gone');

  const refine = f.bodies('refine');
  assert.equal(refine.length, 1, 'one ordinary Refine call for the chunk');
  assert.equal(transcriptionOf(refine[0].text), CHUNK, 'the request\'s transcription is exactly the dictated chunk');
  assert.match(refine[0].text, /NOTE BEFORE THE SELECTION/, 'the existing note is background, never cleaned');
  assert.ok(refine[0].text.indexOf('Existing note words.') < refine[0].text.indexOf(CHUNK));
  assert.match(refine[0].text, /WORDS THE SPEECH RECOGNISER DOUBTED/, 'the one shared Scribe doubt block');
  assert.match(refine[0].text, /⟦dictation⟧/);
  assert.equal(f.state.saved.length, 0, 'a dictated chunk never saves');

  await f.tap('.opc-dictation-chunk');           // paused: plain Finish (the note flow has no Send)
  await settle();
  assert.equal(box.value, 'Existing note words.\n\n## The dictated part\n\n' + UNMARKED, 'the final structure pass landed');
  assert.equal(f.bodies('structure').length, 1, 'one final structure request');
  assert.equal(f.state.saved.length, 0, 'Finish never saves or sends');
});

test('note: an ordinary typed region Refine carries no Scribe doubt block', async () => {
  const f = page({ refineText: CLEAN });
  const box = openNote(f, { text: 'Existing note words.' });
  f.replyDictation(CHUNK, DOUBT);
  await dictatePause(f); await settle();
  await f.tap('.opc-dictation-chunk'); await settle();      // finish the recording: idle again
  const from = box.value.indexOf('Existing note words.');
  box.setSelectionRange(from, from + 'Existing note words.'.length); f.document.activeElement = box;
  f.q('.opc-note-refine').click(); await settle();
  const typed = f.bodies('refine').at(-1);
  assert.equal(transcriptionOf(typed.text), 'Existing note words.', 'the typed selection, exactly');
  assert.doesNotMatch(typed.text, /WORDS THE SPEECH RECOGNISER DOUBTED/, 'typed requests are not Scribe-doubted');
  assert.doesNotMatch(typed.text, /[⟦⟧]/);
});

// KNOWN PRODUCTION FAILURE (reported to the lead, not weakened): note-editor.js close() clears the live edit record when the
// note's text still equals its base, even with a recording open. The queued chunk's writeDraft then calls
// edit-records transition() on the cleared id, which returns null and keepText throws "reading 'outcome'": the chunk is left
// appended but unrefined and unpersisted. A note whose text differs from its base at close (typed first) keeps its chunk.
test('note: Close lets the queued chunk land and refine in the detached editor, and reopening shows the draft; nothing is saved', async () => {
  const f = page({ refineText: CLEAN, structureOps: HEADING });
  const box = openNote(f, { key: 'item:claude:sess1@m1', text: 'Existing note words.' });
  f.replyDictation(CHUNK, DOUBT);
  await f.tap('.opc-dictation-mic'); f.talk();
  f.ctx.opcNoteEditor.close();                    // ✕ while recording: its last chunk is cut and kept
  await settle(120); await f.advance(500); await settle(120);
  assert.equal(f.ctx.opcNoteEditor.text(), null, 'the presentation is closed');
  assert.match(box.value, /The cleaned dictation words are here\./,
    'the queued chunk still appended and refined into the owned note: ' + JSON.stringify(f.state.notices.slice(-2)));
  assert.doesNotMatch(box.value, /[⟦⟧]/);
  assert.match(box.value, /## The dictated part/, 'its final structure pass still landed while detached');
  assert.equal(f.state.saved.length, 0, 'closing is not a Save');

  const again = openNote(f, { key: 'item:claude:sess1@m1', text: '' });
  assert.match(again.value, /The cleaned dictation words are here\./, 'reopening recovers the refined draft');
  assert.match(again.value, /## The dictated part/);
});

test('reply: a dictated chunk lands in its pill with the doubt block, Finish structures it and sends nothing, and a typed Refine has no doubt', async () => {
  const f = page({ refineText: CLEAN, structureOps: HEADING });
  const { box, key } = await openReplyPill(f);
  f.replyDictation(CHUNK, DOUBT);
  await dictatePause(f); await settle();
  let pill = f.ctx.opcReply.reply(key).pills[0];
  assert.equal(pill.text, 'Pill words before.\n\n' + UNMARKED, 'the pill took the chunk and its exact-region Refine');
  assert.equal(box.value, pill.text);
  const refine = f.bodies('refine');
  assert.equal(transcriptionOf(refine.at(-1).text), CHUNK);
  assert.match(refine.at(-1).text, /WORDS THE SPEECH RECOGNISER DOUBTED/);
  assert.match(refine.at(-1).text, /⟦dictation⟧/);
  assert.equal(f.state.sends.length, 0);

  await f.tap('.opc-dictation-chunk'); await settle();      // plain Finish: the reply flow has no Send action
  pill = f.ctx.opcReply.reply(key).pills[0];
  assert.match(pill.text, /## The dictated part/, 'the final structure pass landed in the pill');
  assert.equal(f.bodies('structure').length, 1);
  assert.equal(f.state.sends.length, 0, 'Finish never sends');

  const from = box.value.indexOf('Pill words before.');
  box.setSelectionRange(from, from + 'Pill words before.'.length); f.document.activeElement = box;
  f.q('.opc-note-refine').click(); await settle();
  const typed = f.bodies('refine').at(-1);
  assert.equal(transcriptionOf(typed.text), 'Pill words before.');
  assert.doesNotMatch(typed.text, /WORDS THE SPEECH RECOGNISER DOUBTED/, 'a typed Refine is not Scribe-doubted');
});

test('reply: Close keeps the reply as the owner of a chunk still out; it lands and refines in the stored pill, and reopening shows it', async () => {
  const f = page({ refineText: CLEAN, structureOps: HEADING });
  const { box, key } = await openReplyPill(f);
  f.replyDictation(CHUNK, DOUBT);
  await f.tap('.opc-dictation-mic'); f.talk();
  await f.tap('.opc-dictation-mic');               // ⏸ cuts the chunk; the words are still out
  f.ctx.opcReply.close();
  await settle(120); await f.advance(500); await settle(120);
  assert.equal(f.ctx.opcReply.isOpen(), false);
  const pill = f.ctx.opcReply.reply(key).pills[0];
  assert.equal(pill.text, 'Pill words before.\n\n## The dictated part\n\n' + UNMARKED, 'the stored pill is the owner; it kept the late chunk and its final structure pass');
  assert.equal(f.state.sends.length, 0);

  assert.equal(f.ctx.opcReply.open({ star: { key, ref: null }, who: 'assistant', text: 'The keyboard button stays big while idle.' }), true);
  const again = f.q('textarea');
  assert.equal(again.value, pill.text, 'reopening shows the refined pill');
});
