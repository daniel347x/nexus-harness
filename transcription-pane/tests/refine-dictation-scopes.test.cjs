// 🎙 The real note and Reply dictation mounts (note-editor.js microphone/refine/close, reply.js microphone/refine/close),
// offline: the shared adapter on the actual modules, one dictated chunk appended below the draft and refined as exactly that
// region with the Scribe doubt block; echoed ⟦ ⟧ markers removed; Finish as the final structure pass with no Save or Send;
// ordinary typed Refines carrying no doubt block; a Close that lets queued chunks keep landing and refining into the detached
// note (and the stored Reply), with reopening showing the words. Only the fake page, fake audio and inert provider are test
// fixture; no production behavior is substituted.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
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
function type(f, text) { const box = f.q('textarea'); box.value = text; box.setSelectionRange(text.length, text.length); box.fire('input'); return box; }
function openInstruction(f, text = '') {
  const key = 'item:claude:sess1@instruction';
  assert.equal(f.ctx.opcReply.open({star:{key},who:'assistant',text:'The exact earlier turn.'}),true);
  type(f,text); return f.ctx.opcReply.reply(key);
}
async function finishOnly(f) {
  await f.hold('.opc-dictation-chunk');
  f.q('.opc-dictation-menu').fire('pointerdown');
  f.q('.opc-dictation-finish').click();
  await settle();
}
const WITH_DRAFT = '<<<NOTE-BLOCK>>>\n### The earlier topic\nA summary of the earlier turn.\n<<<REPLY-DRAFT>>>\nMy drafted reply.';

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

test('reply: a dictated chunk lands in its pill with the doubt block, plain Finish structures without sending, and a typed Refine has no doubt', async () => {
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

  await finishOnly(f);                                     // the main recorder's held Finish, not its primary continuation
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

test('reply: explicit recorder continuation waits for the last chunk and structure, then enters Short blocks without a whole-text cleanup', async () => {
  let release;
  const f = page({refineText:raw=>transcriptionOf(raw),writerText:WITH_DRAFT.replace('My drafted reply.', '["First chunk.\\n\\nSecond chunk."]'),beforeStructure:()=>new Promise(done=>{release=done;})});
  openInstruction(f);
  f.replyDictation('First chunk.'); f.replyDictation('Second chunk.');
  await f.tap('.opc-dictation-mic'); f.talk(); await f.tap('.opc-dictation-chunk'); await settle();
  f.talk(); await f.tap('.opc-dictation-mic'); await settle();
  const r=f.ctx.opcReply.reply('item:claude:sess1@instruction');
  assert.equal(f.bodies('refine').length,2);
  assert.equal(r.instruction.meta.cleanedVersion,r.instruction.version || 0);
  assert.equal(f.q('.opc-dictation-chunk').textContent,'📤');
  await f.tap('.opc-dictation-chunk'); await settle();
  assert.equal(typeof release,'function');
  assert.equal(f.state.writers.length,0,'the writer waits for final structure');
  assert.equal(f.state.sends.length,0);
  release(); await settle(160);
  assert.equal(f.state.writers.length,1);
  assert.equal(f.bodies('refine').length,2,'no third cleanup of the complete instruction');
  assert.match(f.state.writers[0].user,/First chunk\.\n\nSecond chunk\./);
  assert.ok(f.state.writers[0].system.endsWith(vm.runInContext('NOTE_WRITER_SHORT_ADDITION',f.ctx)));
  assert.ok(f.state.events.indexOf('structure finished')<f.state.events.indexOf('writer'));
  assert.equal(r.pills.length,1);
  assert.equal(f.q('.opc-note-save').textContent,'Send · 1','the existing Reply Send is the next visible action');
  f.q('.opc-note-save').click(); await settle();
  assert.equal(f.state.sends.length,1);
  assert.match(f.state.sends[0],/REPLY TO AN EARLIER MESSAGE/);
  assert.match(f.state.sends[0],/Summary of what I am replying to/);
  assert.match(f.state.sends[0],/First chunk\.\n\nSecond chunk\./);
});

for (const mode of ['short','full']) test('reply: '+mode+' writer action flushes recording and structure without cleaning the instruction again', async () => {
  const f = page({refineText:raw=>transcriptionOf(raw),writerText:WITH_DRAFT});
  openInstruction(f); f.replyDictation(CHUNK);
  await dictatePause(f); await settle();
  f.q(mode==='short'?'.opc-note-save':'.opc-reply-full').click(); await settle(160);
  assert.equal(f.state.writers.length,1);
  assert.equal(f.bodies('refine').length,1);
  assert.equal(f.bodies('structure').length,1);
  assert.equal(f.state.writers[0].system.endsWith(vm.runInContext('NOTE_WRITER_SHORT_ADDITION',f.ctx)),mode==='short');
  assert.ok(f.state.events.indexOf('structure finished')<f.state.events.indexOf('writer'));
  assert.equal(f.state.sends.length,0);
});

for (const mode of ['short','full']) test('reply: RA&B '+mode+' reuses an exact completed instruction and keeps the existing block writer', async () => {
  const f = page({refineText:raw=>transcriptionOf(raw),writerText:WITH_DRAFT});
  openInstruction(f); f.replyDictation(CHUNK);
  await dictatePause(f); await settle(); await finishOnly(f);
  const r=f.ctx.opcReply.reply('item:claude:sess1@instruction');
  assert.equal(r.instruction.meta.cleanedVersion,r.instruction.version || 0);
  f.q('.opc-note-ras').click(); f.q('.opc-reply-rab-whole-'+mode).click(); await settle(160);
  assert.equal(f.bodies('refine').length,1,'RA&B does not clean completed chunks a second time');
  assert.equal(f.state.writers.length,1);
  assert.equal(f.state.writers[0].system.endsWith(vm.runInContext('NOTE_WRITER_SHORT_ADDITION',f.ctx)),mode==='short');
  assert.match(f.state.writers[0].user,/The dictation words are here\./);
});

test('reply: RA&B default and explicit null optional arguments retain identical whole-text cleanup and writer requests', async () => {
  const results=[];
  for (const explicit of [false,true]) {
    const f=page({exposeReplyChain:true,refineText:'Clean instruction.',writerText:WITH_DRAFT});
    const r=openInstruction(f,'Already clean words.'); r.instruction.refined=r.instruction.text;
    const args=[r,'whole','full',false]; if(explicit)args.push(null);
    assert.equal(await f.ctx.replyChainForTest(...args),'written');
    assert.equal(f.bodies('refine').length,1,'omitted/null still executes the original Refine path');
    results.push({refine:f.bodies('refine')[0].body,writer:f.state.writers[0]});
  }
  assert.deepEqual(results[0],results[1]);
});

for (const dirty of ['typed prefix','later edit']) test('reply: RA&B still cleans an unprocessed '+dirty+' instead of trusting a chunk completion', async () => {
  const f=page({refineText:raw=>transcriptionOf(raw),writerText:WITH_DRAFT});
  openInstruction(f,dirty==='typed prefix'?'Unprocessed prefix.':''); f.replyDictation(CHUNK);
  await dictatePause(f); await settle(); await finishOnly(f);
  const r=f.ctx.opcReply.reply('item:claude:sess1@instruction');
  if(dirty==='later edit')type(f,r.instruction.text+'\n\nTyped later.');
  assert.notEqual(r.instruction.text,r.instruction.refined);
  const expected=r.instruction.text;
  f.q('.opc-note-ras').click(); f.q('.opc-reply-rab-whole-short').click(); await settle(160);
  assert.equal(f.bodies('refine').length,2);
  assert.equal(transcriptionOf(f.bodies('refine').at(-1).text),expected);
});

test('reply: a stale prepared instruction snapshot cannot bypass ordinary Refine', async () => {
  const f=page({exposeReplyChain:true,refineText:raw=>transcriptionOf(raw),writerText:WITH_DRAFT});
  const r=openInstruction(f,'Current words.'); r.instruction.refined=r.instruction.text;
  await f.ctx.replyChainForTest(r,'whole','short',false,{target:r.instruction,text:'Earlier words.'});
  assert.equal(f.bodies('refine').length,1);
  assert.equal(transcriptionOf(f.bodies('refine')[0].text),'Current words.');
});

test('reply: a pill continuation uses captured Reply authority only after structure and the page core Send slot', async () => {
  const original={kind:'captured Manager'},options={origin:original,refineText:raw=>transcriptionOf(raw)};
  let release; options.beforeStructure=()=>new Promise(done=>{release=done;});
  const f=page(options),{key}=await openReplyPill(f);
  f.replyDictation(CHUNK); await dictatePause(f); await settle();
  await f.tap('.opc-dictation-chunk'); await settle();
  assert.equal(f.state.sends.length,0); assert.equal(typeof release,'function');
  options.origin={kind:'another Manager selected later'};
  release(); await settle(160);
  assert.equal(f.state.sends.length,1);
  assert.deepEqual(JSON.parse(JSON.stringify(f.state.sendOptions[0].to)),original,'the exact destination captured at the tap is retained');
  assert.equal(f.state.sendOptions[0].sendId,f.ctx.opcComposer.get().state().recent[0].sendId,'the core owns the one acknowledged Send');
  assert.equal(f.ctx.opcComposer.get().state().pills[f.ctx.opcComposer.get().state().shown.main].text,'','nothing was staged into main');
  assert.match(f.state.sends[0],new RegExp(key.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')));
  assert.match(f.state.sends[0],/REPLY TO AN EARLIER MESSAGE/);
});

test('reply: an unapplied chunk keeps edited words and takes the existing plain Finish without starting a writer or Send', async () => {
  let release;
  const f=page({refineText:raw=>transcriptionOf(raw),writerText:WITH_DRAFT,beforeRefine:()=>new Promise(done=>{release=done;})});
  openInstruction(f); f.replyDictation(CHUNK);
  await dictatePause(f); await settle();
  assert.equal(typeof release,'function');
  type(f,'Words edited while the chunk was refining.');
  await f.tap('.opc-dictation-chunk');
  release(); await settle(160);
  assert.equal(f.state.writers.length,0);
  assert.equal(f.state.sends.length,0);
  assert.equal(f.q('textarea').value,'Words edited while the chunk was refining.');
  const source=f.ctx.opcReply.reply('item:claude:sess1@instruction').instruction;
  assert.equal(source.text,'Words edited while the chunk was refining.');
  assert.equal(JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot.pills.find(p=>p.id===source.id).text,source.text);
  assert.equal(Object.values(f.ctx.opcComposer.get().state().pills).some(p=>p.alt?.parked),false,'no parked alternate owns another copy');
});

test('reply: primary continuation cleans an unprocessed prefix before the existing Short block writer', async () => {
  const f=page({refineText:raw=>transcriptionOf(raw),writerText:WITH_DRAFT});
  openInstruction(f,'Unprocessed typed prefix.'); f.replyDictation(CHUNK);
  await dictatePause(f); await settle();
  await f.tap('.opc-dictation-chunk'); await settle(160);
  assert.equal(f.bodies('refine').length,2,'one chunk Refine and the necessary cleanup of the still-unprocessed instruction');
  assert.equal(transcriptionOf(f.bodies('refine').at(-1).text),'Unprocessed typed prefix.\n\n'+CHUNK);
  assert.equal(f.state.writers.length,1);
  assert.equal(f.state.sends.length,0);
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
  assert.equal(pill.text, 'Pill words before.\n\n' + UNMARKED, 'the stored pill is the owner; it kept the late chunk cleanup');
  assert.equal(f.bodies('structure').length,0,'Close cuts but does not Finish or add a background structure pass');
  assert.equal(f.state.sends.length, 0);

  assert.equal(f.ctx.opcReply.open({ star: { key, ref: null }, who: 'assistant', text: 'The keyboard button stays big while idle.' }), true);
  const again = f.q('textarea');
  assert.equal(again.value, pill.text, 'reopening shows the refined pill');
});
