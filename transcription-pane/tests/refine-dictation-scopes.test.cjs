// 🎙 The real note and Reply dictation mounts on the One-Pass Two-Box flow, offline: the shared
// adapter on the actual modules. Reply and chat-turn notes (context.item) run chunk -> idle
// background structure -> block plan on the uncropped speaking box; Scribe doubts ride the chunk
// Refine request and echoed ⟦ ⟧ marks are removed; a Close lets a queued chunk keep landing,
// refining, structuring and planning in the core pill; Finish without Send never saves or sends;
// Send triggers one final structure+plan pass when dirty and sends once with zero extra Refine.
// Session, View and plain notes keep the legacy Edit Note dictation lane intact. Only the fake
// page, fake audio and inert provider are test fixture; no production behavior is substituted.
const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settle } = require('./dictation-scopes-fixture.cjs');

const CHUNK = 'The dictation words are here.';
const DOUBT = [{ start: 4, end: 13, text: 'dictation' }];
const CLEAN = 'The cleaned ⟦dictation⟧ words are here.';   // the provider echoes the doubt marks despite the prompt
const UNMARKED = 'The cleaned dictation words are here.';
const HEADING = [{ op: 'heading', find: UNMARKED, replace: '## The dictated part\n\n' + UNMARKED }];
const HEADING_STRUCTURED = 'Existing note words.\n\n## The dictated part\n\n' + UNMARKED;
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
const draftLines = said => {
  const m = said.match(/<numbered-draft>\n([\s\S]*?)\n<\/numbered-draft>/);
  return m ? m[1].split('\n').length : 1;
};

function openNote(f, { key = 'item:claude:sess1@m1', text = '', context } = {}) {
  assert.equal(f.ctx.opcNoteEditor.open({ title: 'Note', key, text, context: context === undefined ? { item: key } : context,
    message: { text: 'The message.' }, save: async (savedText, capture) => { f.state.saved.push({ text: savedText, capture }); return { ok: true }; } }), true);
  return f.q('textarea');
}
// One uncropped speaking-box pill on the Two-Box Reply view, with Dan's words in it.
async function openReplyPill(f, text = 'Pill words before.') {
  const key = 'item:claude:sess1@m2';
  assert.equal(f.ctx.opcReply.open({ star: { key, ref: null }, who: 'assistant', text: 'The keyboard button stays big while idle.' }), true);
  const box = f.q('textarea'), r = f.ctx.opcReply.reply(key);
  const c = f.ctx.opcComposer.get();
  assert.equal((c.state().order[r.box] || []).length, 1, 'one speaking-box pill');
  if (text) { box.value = text; box.fire('input'); }
  assert.equal(r.pill.text, text);
  return { box, key };
}
async function dictatePause(f) {
  await f.tap('.opc-dictation-mic');            // start
  f.talk();                                      // one second of audio
  await f.tap('.opc-dictation-mic');            // ⏸: the chunk goes now
}
function type(f, text) { const box = f.q('textarea'); box.value = text; box.setSelectionRange(text.length, text.length); box.fire('input'); return box; }
function openInstruction(f, text = '') {
  const key = 'item:claude:sess1@instruction';
  assert.equal(f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'The exact earlier turn.' }), true);
  type(f, text); return f.ctx.opcReply.reply(key);
}
async function finishOnly(f) {
  await f.hold('.opc-dictation-chunk');
  f.q('.opc-dictation-menu').fire('pointerdown');
  f.q('.opc-dictation-finish').click();
  await settle();
}

// --------------------------------------------------------------------------- Chat-turn note (context.item): Two-Box flow

test('note (context.item): a dictated chunk appends and refines as exactly its region with the Scribe doubt, removes echoed marks, auto-structures and plans on idle, and Finish never saves', async () => {
  const f = page({ refineText: CLEAN, structureOps: HEADING });
  const box = openNote(f, { text: 'Existing note words.' });
  const c = f.ctx.opcComposer.get(), boxId = 'note:item:claude:sess1@m1';
  f.replyDictation(CHUNK, DOUBT);
  await dictatePause(f);
  await settle(120);
  assert.equal(box.value, HEADING_STRUCTURED,
    'the chunk landed below a blank line, its Refine replaced only that region, and idle autoPlan structured it');
  assert.doesNotMatch(box.value, /[⟦⟧]/, 'the doubt marks the provider echoed are gone');

  const refine = f.bodies('refine');
  assert.equal(refine.length, 1, 'one ordinary Refine call for the chunk; zero extra Refine');
  assert.equal(transcriptionOf(refine[0].text), CHUNK, 'the request\'s transcription is exactly the dictated chunk');
  assert.match(refine[0].text, /NOTE BEFORE THE SELECTION/, 'the existing note is background, never cleaned');
  assert.ok(refine[0].text.indexOf('Existing note words.') < refine[0].text.indexOf(CHUNK));
  assert.match(refine[0].text, /WORDS THE SPEECH RECOGNISER DOUBTED/, 'the one shared Scribe doubt block');
  assert.match(refine[0].text, /⟦dictation⟧/);
  assert.equal(f.bodies('structure').length, 1, 'one background structure pass when the chunk settles');
  assert.equal(f.state.plans.length, 1, 'one block plan after the structure pass');
  assert.ok(f.state.events.indexOf('structure finished') < f.state.events.indexOf('plan'), 'the plan follows structure');
  const pill = c.state().pills[c.state().shown[boxId]];
  assert.equal(pill.meta.plan.snapshotText, box.value, 'the plan snapshot is the structured speaking box');
  assert.equal(f.state.saved.length, 0, 'a dictated chunk never saves');

  await finishOnly(f);
  await settle();
  assert.equal(box.value, HEADING_STRUCTURED, 'Finish without Save leaves the words unchanged');
  assert.equal(f.bodies('structure').length, 1, 'Finish adds no extra structure pass when everything is current');
  assert.equal(f.state.plans.length, 1);
  assert.equal(f.state.saved.length, 0, 'Finish never saves or sends');
});

test('note (context.item): an ordinary typed region Refine carries no Scribe doubt block', async () => {
  const f = page({ refineText: CLEAN });
  const box = openNote(f, { text: 'Existing note words.' });
  const c = f.ctx.opcComposer.get(), boxId = 'note:item:claude:sess1@m1';
  f.replyDictation(CHUNK, DOUBT);
  await dictatePause(f); await settle(120);
  await finishOnly(f); await settle();                    // finish without saving: idle again
  const from = box.value.indexOf('Existing note words.');
  box.setSelectionRange(from, from + 'Existing note words.'.length); f.document.activeElement = box;
  c.refine(c.state().shown[boxId], { selectionStart: from, selectionEnd: from + 'Existing note words.'.length });
  await settle(120);
  const typed = f.bodies('refine').at(-1);
  assert.equal(f.bodies('refine').length, 2, 'one chunk Refine and the typed Refine only');
  assert.equal(transcriptionOf(typed.text), 'Existing note words.', 'the typed selection, exactly');
  assert.doesNotMatch(typed.text, /WORDS THE SPEECH RECOGNISER DOUBTED/, 'typed requests are not Scribe-doubted');
  assert.doesNotMatch(typed.text, /[⟦⟧]/);
});

test('note (context.item): Close lets the queued chunk land, refine, structure and plan in the core pill, and reopening shows the draft; nothing is saved', async () => {
  const f = page({ refineText: CLEAN, structureOps: HEADING });
  openNote(f, { key: 'item:claude:sess1@m1', text: 'Existing note words.' });
  const c = f.ctx.opcComposer.get(), id = c.state().shown['note:item:claude:sess1@m1'];
  f.replyDictation(CHUNK, DOUBT);
  await f.tap('.opc-dictation-mic'); f.talk();
  f.ctx.opcNoteEditor.close();                    // ✕ while recording: its last chunk is cut and kept
  await settle(120); await f.advance(500); await settle(120);
  assert.equal(f.ctx.opcNoteEditor.text(), null, 'the presentation is closed');
  const kept = c.state().pills[id], snapshot = JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot.pills.find(p => p.id === id);
  assert.equal(kept.text, HEADING_STRUCTURED,
    'the queued chunk landed, refined, structured and planned into the owned note: ' + JSON.stringify(f.state.notices.slice(-2)));
  assert.doesNotMatch(kept.text, /[⟦⟧]/);
  assert.equal(snapshot.text, kept.text, 'the actual core words survive reload');
  assert.equal(f.bodies('refine').length, 1, 'the late chunk refined once');
  assert.equal(f.bodies('structure').length, 1, 'background structure runs once in the detached note');
  assert.equal(f.state.plans.length, 1, 'background block planning runs once in the detached note');
  assert.equal(f.state.saved.length, 0, 'closing is not a Save');

  const again = openNote(f, { key: 'item:claude:sess1@m1', text: '' });
  assert.equal(again.value, kept.text, 'reopening recovers the refined draft');
  assert.equal(again.value, snapshot.text);
});

test('note (context.item): Save on a dirty note runs one final structure+plan pass before saving through mark_note_parts', async () => {
  const f = page({
    structureOps: HEADING,
    planText: (body, said) => JSON.stringify({
      blocks: [{ id: 'b1', kind: 'related', heading: 'Dictated part', summary: 'A note summary.', ranges: [[1, draftLines(said)]], glue: [] }],
      omit: [], feedback: null,
    }),
  });
  openNote(f, { text: '' });
  type(f, 'First note line.');
  f.q('.opc-note-save').click();                // Save immediately, before the typing debounce
  await settle(200);
  assert.equal(f.bodies('refine').length, 0, 'typed words need no Refine');
  assert.equal(f.bodies('structure').length, 1, 'one final structure pass');
  assert.equal(f.state.plans.length, 1, 'one final plan');
  assert.ok(f.state.events.indexOf('structure finished') < f.state.events.indexOf('plan'));
  assert.equal(f.state.saved.length, 1);
  const saved = f.state.saved[0];
  assert.equal(saved.text, '**Topic summary:**\n### Dictated part\nA note summary.\n\n**Dan\'s words:**\nFirst note line.');
  assert.ok(Array.isArray(saved.capture.parts));
  assert.equal(saved.capture.parts.map(p => p.text).join(''), saved.text);
  assert.equal(saved.capture.base, '');
});

// --------------------------------------------------------------------------- Legacy session / view / plain note dictation

for (const [label, context] of [
  ['session', { session: 'session:claude:sess1', title: 'Manager-Session-1' }],
  ['view', { view: { title: 'View root', renders: [{ label: 'Root', request: { root_handle: 'node-1' } }] } }],
  ['plain', null],
]) {
  test('note (' + label + '): legacy Edit Note dictation keeps its chunk Refine, Scribe doubt, no autoPlan, and Finish structure without Save', async () => {
    const f = page({ refineText: CLEAN, structureOps: HEADING });
    const box = openNote(f, { key: 'legacy-' + label, text: 'Existing note words.', context });
    assert.equal(f.q('.opc-plan-pills'), null, 'no Two-Box planner UI on a ' + label + ' note');
    f.replyDictation(CHUNK, DOUBT);
    await dictatePause(f); await settle(120);
    assert.equal(box.value, 'Existing note words.\n\n' + UNMARKED, 'the chunk refined its exact region and removed echoed marks');
    assert.equal(f.bodies('refine').length, 1);
    assert.match(f.bodies('refine')[0].text, /NOTE MODE/);
    assert.match(f.bodies('refine')[0].text, /WORDS THE SPEECH RECOGNISER DOUBTED/);
    assert.equal(f.bodies('structure').length, 0, 'the legacy note lane starts no background structure pass');
    assert.equal(f.state.plans.length, 0, 'the legacy note lane starts no block planner');
    assert.equal(f.state.saved.length, 0);

    await finishOnly(f); await settle(120);
    assert.equal(box.value, 'Existing note words.\n\n## The dictated part\n\n' + UNMARKED, 'Finish runs the final structure pass');
    assert.equal(f.bodies('structure').length, 1);
    assert.equal(f.state.plans.length, 0);
    assert.equal(f.state.saved.length, 0, 'Finish never saves');
  });
}

// --------------------------------------------------------------------------- Reply: Two-Box flow

test('reply: a dictated chunk lands in its speaking-box pill with the doubt block, idle autoPlan structures and plans without sending, and a typed Refine has no doubt', async () => {
  const f = page({ refineText: CLEAN, structureOps: HEADING });
  const { box, key } = await openReplyPill(f);
  f.replyDictation(CHUNK, DOUBT);
  await dictatePause(f); await settle(120);
  let r = f.ctx.opcReply.reply(key);
  assert.equal(r.pill.text, 'Pill words before.\n\n## The dictated part\n\n' + UNMARKED,
    'the pill took the chunk, its exact-region Refine, and idle structure+plan');
  assert.equal(box.value, r.pill.text);
  assert.equal(f.bodies('refine').length, 1, 'one chunk Refine only; zero extra whole-text cleanup');
  const refine = f.bodies('refine');
  assert.equal(transcriptionOf(refine.at(-1).text), CHUNK);
  assert.match(refine.at(-1).text, /WORDS THE SPEECH RECOGNISER DOUBTED/);
  assert.match(refine.at(-1).text, /⟦dictation⟧/);
  assert.equal(f.bodies('structure').length, 1, 'one background structure pass');
  assert.equal(f.state.plans.length, 1, 'one block plan');
  assert.equal(f.state.sends.length, 0);

  await finishOnly(f);                                     // the main recorder's held Finish, not its primary continuation
  await settle();
  r = f.ctx.opcReply.reply(key);
  assert.equal(r.pill.text, box.value, 'Finish without Send leaves the words unchanged');
  assert.equal(f.bodies('structure').length, 1);
  assert.equal(f.state.plans.length, 1);
  assert.equal(f.state.sends.length, 0, 'Finish never sends');

  const from = box.value.indexOf('Pill words before.');
  box.setSelectionRange(from, from + 'Pill words before.'.length); f.document.activeElement = box;
  const c = f.ctx.opcComposer.get(), boxId = 'reply:' + key;
  c.refine(c.state().shown[boxId], { selectionStart: from, selectionEnd: from + 'Pill words before.'.length });
  await settle(120);
  const typed = f.bodies('refine').at(-1);
  assert.equal(f.bodies('refine').length, 2, 'the chunk Refine and the typed Refine only');
  assert.equal(transcriptionOf(typed.text), 'Pill words before.');
  assert.doesNotMatch(typed.text, /WORDS THE SPEECH RECOGNISER DOUBTED/, 'a typed Refine is not Scribe-doubted');
});

test('reply: explicit recorder continuation waits for the last chunk, final structure and plan, then sends with zero extra Refine', async () => {
  const releases = [];
  const f = page({ refineText: raw => transcriptionOf(raw), beforeStructure: () => new Promise(done => { releases.push(done); }) });
  openInstruction(f);
  const key = 'item:claude:sess1@instruction';
  const c = f.ctx.opcComposer.get(), boxId = 'reply:' + key;
  const pillId = c.state().shown[boxId];
  f.replyDictation('First chunk.'); f.replyDictation('Second chunk.');
  await f.tap('.opc-dictation-mic'); f.talk(); await f.tap('.opc-dictation-chunk'); await settle(80);
  f.talk(); await f.tap('.opc-dictation-mic'); await settle(80);
  assert.equal(f.bodies('refine').length, 1, 'first chunk refined; the second waits behind the running structure');
  assert.equal(releases.length, 1, 'the first background structure is in flight');
  assert.equal(f.q('.opc-dictation-chunk').textContent, '📤');

  await f.tap('.opc-dictation-chunk'); await settle(80);  // paused primary continuation
  assert.equal(f.state.plans.length, 0, 'planning waits for the final structure');
  assert.equal(f.state.sends.length, 0, 'Send waits for the last chunk and final pass');

  releases.shift()(); await settle(160);                 // first structure finishes; chunk 2 lands + refines; finish structure starts
  assert.equal(f.bodies('refine').length, 2, 'the second chunk refined once');
  assert.equal(f.state.plans.length, 0, 'still waiting on the final structure');
  assert.equal(f.state.sends.length, 0);
  assert.ok(releases.length >= 1, 'the finish-enqueued structure is in flight');
  while (releases.length) releases.shift()(); await settle(200);

  assert.equal(f.bodies('refine').length, 2, 'no third whole-text cleanup of the complete reply');
  assert.equal(f.state.plans.length, 1, 'one block plan after the final structure');
  assert.equal(f.state.sends.length, 1, 'the continuation sent once');
  const sent = f.state.sends[0];
  assert.match(sent, /REPLY TO AN EARLIER MESSAGE/);
  assert.match(sent, /Summary of what I am replying to/);
  assert.match(sent, /First chunk\.\n\nSecond chunk\./);
  assert.equal(c.state().pills[pillId], undefined, 'the acknowledged Reply pill is removed');
});

test('reply: Send while dirty and recording flushes the chunk, runs one final structure+plan pass, and sends once', async () => {
  const ops = [{ op: 'heading', find: CHUNK, replace: '## The dictated part\n\n' + CHUNK }];
  const f = page({
    refineText: raw => transcriptionOf(raw),
    structureOps: ops,
    planText: (body, said) => JSON.stringify({
      blocks: [{ id: 'b1', kind: 'related', heading: 'Dictated part', summary: 'Summary of the dictated part.', ranges: [[1, draftLines(said)]], glue: [] }],
      omit: [], feedback: null,
    }),
  });
  const key = 'item:claude:sess1@instruction';
  f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'The exact earlier turn.' });
  const c = f.ctx.opcComposer.get();
  const box = f.q('textarea'); box.value = 'Typed opening.'; box.fire('input');
  f.replyDictation(CHUNK);
  await f.tap('.opc-dictation-mic'); f.talk();
  f.q('.opc-note-save').click();                 // Send while recording and dirty
  await settle(200);

  assert.equal(f.bodies('refine').length, 1, 'the flushed chunk refined once; zero whole-text cleanup');
  assert.equal(f.bodies('structure').length, 1, 'one final structure pass');
  assert.equal(f.state.plans.length, 1, 'one final plan');
  assert.ok(f.state.events.indexOf('refine') < f.state.events.indexOf('structure entered'));
  assert.ok(f.state.events.indexOf('structure finished') < f.state.events.indexOf('plan'));
  assert.ok(f.state.events.indexOf('plan') < f.state.events.indexOf('send'));
  assert.equal(f.state.sends.length, 1);
  assert.ok(f.state.sends[0].includes('Typed opening.\n\n## The dictated part\n\nThe dictation words are here.'));
  assert.ok(f.state.sends[0].includes('Summary of what I am replying to'));
});

test('reply: a Send while planning uses the captured destination only after the plan and the page core Send slot', async () => {
  const original = { kind: 'captured Manager' };
  let release;
  const options = {
    origin: original,
    refineText: raw => transcriptionOf(raw),
    beforePlan: () => new Promise(done => { release = done; }),
  };
  const f = page(options);
  const { key, box } = await openReplyPill(f, 'Reply words.');
  f.replyDictation(CHUNK); await dictatePause(f); await settle(80);
  assert.equal(typeof release, 'function', 'the idle block planner is in flight');
  assert.equal(f.state.sends.length, 0);
  f.q('.opc-note-save').click(); await settle(40);
  assert.equal(f.state.sends.length, 0, 'Send waits for the running plan');
  options.origin = { kind: 'another Manager selected later' };
  release(); await settle(160);
  const c = f.ctx.opcComposer.get();
  assert.equal(f.state.sends.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(f.state.sendOptions[0].to)), original, 'the exact destination captured at the tap is retained');
  assert.equal(f.state.sendOptions[0].sendId, c.state().recent[0].sendId, 'the core owns the one acknowledged Send');
  assert.equal(c.state().pills[c.state().shown.main].text, '', 'nothing was staged into main');
  assert.match(f.state.sends[0], new RegExp(key.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
  assert.match(f.state.sends[0], /REPLY TO AN EARLIER MESSAGE/);
  assert.ok(box);
});

test('reply: an unapplied chunk keeps edited words and takes the existing plain Finish without sending', async () => {
  let release;
  const f = page({ refineText: raw => transcriptionOf(raw), beforeRefine: () => new Promise(done => { release = done; }) });
  openInstruction(f);
  const c = f.ctx.opcComposer.get(), boxId = 'reply:item:claude:sess1@instruction';
  f.replyDictation(CHUNK);
  await dictatePause(f); await settle(40);
  assert.equal(typeof release, 'function', 'the chunk Refine is running');
  type(f, 'Words edited while the chunk was refining.');
  release(); await settle(200);
  assert.equal(f.state.sends.length, 0, 'an unapplied chunk never sends');
  assert.equal(f.q('textarea').value, 'Words edited while the chunk was refining.');
  const pill = c.state().pills[c.state().shown[boxId]];
  assert.equal(pill.text, 'Words edited while the chunk was refining.');
  assert.equal(JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot.pills.find(p => p.id === pill.id).text, pill.text);
  assert.equal(Object.values(c.state().pills).some(p => p.alt?.parked), false, 'no parked alternate owns another copy');

  await f.tap('.opc-dictation-chunk'); await settle(120);  // paused primary action falls back to Finish only
  assert.equal(f.state.sends.length, 0, 'Finish only sends nothing after an unapplied chunk');
  assert.match(c.state().pills[pill.id].note, /Finish only; nothing was sent/);
  assert.equal(f.q('textarea').value, 'Words edited while the chunk was refining.');
});

test('reply: Close keeps the reply as the owner of a chunk still out; it lands, refines and plans in the stored pill, and reopening shows it', async () => {
  const f = page({ refineText: CLEAN, structureOps: HEADING });
  const { key } = await openReplyPill(f);
  f.replyDictation(CHUNK, DOUBT);
  await f.tap('.opc-dictation-mic'); f.talk();
  await f.tap('.opc-dictation-mic');               // ⏸ cuts the chunk; the words are still out
  f.ctx.opcReply.close();
  await settle(120); await f.advance(500); await settle(120);
  assert.equal(f.ctx.opcReply.isOpen(), false);
  const pill = f.ctx.opcReply.reply(key).pill;
  assert.equal(pill.text, 'Pill words before.\n\n## The dictated part\n\n' + UNMARKED,
    'the stored pill is the owner; it kept the late chunk cleanup and auto structure+plan');
  assert.equal(f.bodies('refine').length, 1);
  assert.equal(f.bodies('structure').length, 1, 'background structure runs in the detached stored pill');
  assert.equal(f.state.plans.length, 1, 'background plan runs in the detached stored pill');
  assert.equal(f.state.sends.length, 0);

  assert.equal(f.ctx.opcReply.open({ star: { key, ref: null }, who: 'assistant', text: 'The keyboard button stays big while idle.' }), true);
  const again = f.q('textarea');
  assert.equal(again.value, pill.text, 'reopening shows the refined, structured and planned pill');
});
