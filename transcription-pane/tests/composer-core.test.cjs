/* Pure production-core proofs. No audio, provider, browser or transport is used. */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const C = require('../static/composer-core.js');

function rig(selected = 'Manager A', { backgroundStructure = null } = {}) {
  let state = C.initial({ selected }), effects = [], serial = 0;
  const event = e => {
    const before = JSON.stringify(state);
    const out = C.reduce(state, e, { sendId: () => 'saved-send-' + ++serial, backgroundStructure });
    assert.equal(JSON.stringify(state), before, 'the reducer never changes its input');
    if (!out.refused) state = out.state;
    effects = out.effects;
    return out;
  };
  const act = e => { const out = event(e); assert.equal(out.refused, null, JSON.stringify(e)); return out; };
  return {
    get s() { return state; }, get effects() { return effects; }, event, act,
    type: (pill, text) => act({ type: 'type', pill, text }),
    done: (pill, result) => act({ type: 'jobDone', pill, jobId: state.pills[pill].work[0].id, result }),
    cut(text) { act({ type: 'say', words: text }); return act({ type: 'chunk' }); },
  };
}
const write = (r, box, kind = 'reply') => r.act({ type: 'openBox', box, kind, title: box, to: box + ' destination' });
const clean = (r, id) => r.done(id, r.s.pills[id].work[0].passage.toUpperCase());

test('R1: state and effects own detached destination records and one current pill text', () => {
  const to = { executionId: 'manager-a', generation: 2, title: 'Manager A' };
  const r = rig(to); r.type('p1', 'words');
  const out = r.act({ type: 'send', pill: 'p1', to });
  assert.equal(r.s.pills.p1.text, 'words');
  assert.equal(r.s.pills.p2.text, '');
  to.title = 'changed outside the core';
  assert.equal(r.s.pills.p1.to.title, 'Manager A');
  out.effects.find(e => e.job === 'send').to.title = 'changed outside the state';
  assert.equal(r.s.pills.p1.to.title, 'Manager A');
});

test('R2/R4: reverse transcription answers still append and clean in cut order', () => {
  const r = rig(); r.act({ type: 'record' });
  r.cut('one'); r.cut('two'); r.cut('three');
  r.act({ type: 'heard', chunk: 3, text: 'three' });
  r.act({ type: 'heard', chunk: 2, text: 'two' });
  assert.equal(r.s.pills.p1.text, '');
  assert.equal(r.effects.filter(e => e.do === 'run').length, 0);
  r.act({ type: 'heard', chunk: 1, text: 'one', doubted: [{ start: 0, end: 3, text: 'one' }] });
  assert.equal(r.s.pills.p1.text, 'one');
  assert.equal(r.s.pills.p1.work.filter(j => j.stage === 'cleaning').length, 1);
  assert.equal(r.s.chunks[1].doubted[0].text, 'one');
  clean(r, 'p1'); assert.equal(r.s.pills.p1.text, 'ONE\n\ntwo');
  clean(r, 'p1'); assert.equal(r.s.pills.p1.text, 'ONE\n\nTWO\n\nthree');
  clean(r, 'p1'); assert.equal(r.s.pills.p1.text, 'ONE\n\nTWO\n\nTHREE');
  assert.deepEqual(r.s.pills.p1.work, []);
});

test('chunk cleanup keeps the raw chunk and earlier words in the one persisted Undo slot',()=>{
  const r=rig();r.type('p1','Earlier words.');r.act({type:'record'});r.cut('raw chunk words');
  r.act({type:'heard',chunk:1,text:'raw chunk words'});r.done('p1','Clean chunk words.');
  const raw='Earlier words.\n\nraw chunk words',cleaned='Earlier words.\n\nClean chunk words.';
  assert.equal(r.s.pills.p1.text,cleaned);
  assert.equal(r.s.pills.p1.undo,raw);
  const restored=C.fromSnapshot(C.snapshot(r.s));
  assert.equal(restored.pills.p1.text,cleaned);
  assert.equal(restored.pills.p1.undo,raw);
  const undone=C.reduce(restored,{type:'undo',pill:'p1'}).state;
  assert.equal(undone.pills.p1.text,raw);
  assert.equal(undone.pills.p1.undo,cleaned);
  const redone=C.reduce(undone,{type:'undo',pill:'p1'}).state;
  assert.equal(redone.pills.p1.text,cleaned);
  assert.equal(redone.pills.p1.undo,raw);
});

test('R2: an empty visible pill with uncut audio can still be left with ＋', () => {
  const r = rig(); r.act({ type: 'record' }); r.act({ type: 'say', audio: true });
  r.act({ type: 'plus', box: 'main' });
  assert.equal(r.s.chunks[1].pill, 'p1');
  assert.equal(r.s.shown.main, 'p2');
  r.act({ type: 'say', audio: true }); r.act({ type: 'pause' });
  assert.equal(r.s.chunks[2].pill, 'p2');
});

test('R2: each change of the pill or box in front cuts before changing the view', () => {
  const r = rig(); r.type('p1', 'first');
  r.act({ type: 'plus', box: 'main' }); r.type('p2', 'second');
  r.act({ type: 'record' }); r.act({ type: 'say', words: 'before tap' });
  r.act({ type: 'tapPill', pill: 'p1' }); assert.equal(r.s.chunks[1].pill, 'p2');
  r.act({ type: 'say', words: 'before note' }); write(r, 'note:a', 'note');
  assert.equal(r.s.chunks[2].pill, 'p1');
  const note = r.s.shown['note:a'];
  r.act({ type: 'say', words: 'inside note' }); r.act({ type: 'closeBox', box: 'note:a' });
  assert.equal(r.s.chunks[3].pill, note);
  r.act({ type: 'say', words: 'before delete' }); r.act({ type: 'delete', pill: 'p1', confirmed: true });
  assert.equal(r.s.chunks[4].pill, 'p1');
  r.act({ type: 'say', words: 'before restore' });
  const shown = r.s.shown.main; r.act({ type: 'restore' });
  assert.equal(r.s.chunks[5].pill, shown);
  r.act({ type: 'say', words: 'before Send' }); r.act({ type: 'send', pill: 'p1' });
  assert.equal(r.s.chunks[6].pill, 'p1');
  assert.notEqual(r.s.shown.main, 'p1');
});

test('R3: a waiting pill is frozen, but new dictated words open their own pill', () => {
  const r = rig(); r.act({ type: 'record' }); r.cut('first');
  r.act({ type: 'send', pill: 'p1' }); r.act({ type: 'tapPill', pill: 'p1' });
  assert.match(r.event({ type: 'type', pill: 'p1', text: 'changed' }).refused, /Cancel send/);
  r.cut('later');
  const latest = r.s.shown.main;
  assert.notEqual(latest, 'p1');
  assert.equal(r.s.chunks[2].pill, latest);
  assert.equal(r.s.pills.p1.phase, 'waiting');
});

test('R4/R5: two pills refine independently but only one Send runs at a time', () => {
  const r = rig(); r.type('p1', 'first'); r.act({ type: 'send', pill: 'p1', refineFirst: true });
  r.type('p2', 'second'); r.act({ type: 'send', pill: 'p2', refineFirst: true });
  assert.equal(r.s.pills.p1.work[0].kind, 'refine');
  assert.equal(r.s.pills.p2.work[0].kind, 'refine');
  r.done('p1', 'First.'); r.done('p2', 'Second.');
  assert.equal(r.s.sendingNow, 'p1');
  assert.equal(r.s.pills.p2.phase, 'waiting');
  assert.match(C.status(r.s, 'p2'), /another pill is on its way/);
  r.done('p1', {});
  assert.equal(r.s.sendingNow, 'p2');
  assert.equal(r.effects.filter(e => e.job === 'send').length, 1);
  assert.equal(C.status(r.s, 'p1'), '');
});

test('real Refine passage: selection wins and unselected words stay byte-for-byte', () => {
  const r = rig(), text = 'prefix\n\n---\n\nrough words\n\nsuffix';
  r.type('p1', text);
  const from = text.indexOf('rough'), to = from + 'rough words'.length;
  r.act({ type: 'refine', pill: 'p1', selectionStart: from, selectionEnd: to, afterBreak: true });
  assert.deepEqual(r.s.pills.p1.work[0].region, globalThis.opcRefineCore.passage(text, from, to, true));
  r.done('p1', 'Clean words.');
  assert.equal(r.s.pills.p1.text, text.slice(0, from) + 'Clean words.' + text.slice(to));
  assert.equal(r.s.pills.p1.undo, text);
  r.act({ type: 'undo', pill: 'p1' }); assert.equal(r.s.pills.p1.text, text);
});

test('real Refine passage: After --- ignores fenced break lines and keeps boundary whitespace', () => {
  const r = rig(), text = 'keep\n\n---\n\n```\n---\n```\n\nrough\n\n';
  r.type('p1', text); r.act({ type: 'refine', pill: 'p1', afterBreak: true });
  const job = r.s.pills.p1.work[0], region = globalThis.opcRefineCore.passage(text, undefined, undefined, true);
  assert.deepEqual(job.region, region);
  assert.equal(job.passage, '```\n---\n```\n\nrough');
  r.done('p1', 'Clean.');
  assert.equal(r.s.pills.p1.text, 'keep\n\n---\n\nClean.\n\n');
});

test('RA&S carries the real selection through its queued Refine and sends the whole pill', () => {
  const r = rig(), text = 'prefix\n\nrough words\n\nsuffix', from = text.indexOf('rough');
  r.type('p1', text);
  r.act({ type: 'send', pill: 'p1', refineFirst: true, selectionStart: from, selectionEnd: from + 11, afterBreak: true });
  assert.equal(r.s.pills.p1.work[0].passage, 'rough words');
  r.done('p1', 'Clean words.');
  assert.equal(r.s.pills.p1.text, 'prefix\n\nClean words.\n\nsuffix');
  assert.equal(r.s.pills.p1.phase, 'sending');
});

test('RA&S After --- uses the real break passage before its one Send', () => {
  const r = rig(); r.type('p1', 'keep this\n\n---\n\nrough words\n');
  r.act({ type: 'send', pill: 'p1', refineFirst: true, afterBreak: true });
  assert.equal(r.s.pills.p1.work[0].passage, 'rough words');
  r.done('p1', 'Clean words.');
  assert.equal(r.s.pills.p1.text, 'keep this\n\n---\n\nClean words.\n');
  assert.equal(r.s.pills.p1.phase, 'sending');
});

test('real structure plan/apply runs at Finish, with one Undo and no background pass', () => {
  const r = rig(), text = 'one two three four';
  r.type('p1', text); r.act({ type: 'record' }); r.act({ type: 'finish', send: false });
  assert.equal(r.s.pills.p1.work[0].kind, 'structure');
  const ops = [{ op: 'heading', find: text, replace: '### Heading\n\n' + text }];
  const edits = globalThis.opcStructure.plan(text, ops).edits;
  const expected = globalThis.opcStructure.apply(text, edits).text;
  r.done('p1', ops);
  assert.equal(r.s.pills.p1.text, expected);
  assert.equal(r.s.pills.p1.undo, text);
  assert.deepEqual(r.s.pills.p1.work, []);
});

// Dan, 2026-12-13: structure while no chunk is en route; later chunks follow the pass's completion.
const mainOnly = box => box.kind === 'main';
const heading = find => [{ op: 'heading', find, replace: '## Heading\n\n' + find }];
test('background pass: drained chunks start one pass, a chunk cut during it waits behind it, one pass per drained state', () => {
  const r = rig('Manager A', { backgroundStructure: mainOnly });
  r.act({ type: 'record' });
  r.cut('a'); r.act({ type: 'heard', chunk: 1, text: 'first words of the draft' });
  r.cut('b');                                                   // chunk 2 en route: chunk 1 draining is not enough
  clean(r, 'p1');
  assert.deepEqual(r.s.pills.p1.work.map(j => j.kind), ['chunk'], 'no pass while a chunk is en route');
  r.act({ type: 'heard', chunk: 2, text: 'second words here' }); clean(r, 'p1');
  assert.deepEqual(r.s.pills.p1.work.map(j => [j.kind, j.stage, !!j.background]), [['structure', 'running', true]]);
  assert.equal(r.effects.filter(e => e.do === 'run' && e.job === 'structure').length, 1);
  const base = r.s.pills.p1.text;
  r.cut('c'); r.act({ type: 'heard', chunk: 3, text: 'third words arrive meanwhile' });
  assert.equal(r.s.pills.p1.text, base, 'a chunk heard during the pass waits; its words are not appended yet');
  assert.deepEqual(r.s.pills.p1.work.map(j => [j.kind, j.stage]), [['structure', 'running'], ['chunk', 'waiting']]);
  const ops = heading('FIRST WORDS OF THE DRAFT'), S = globalThis.opcStructure;
  const structured = S.apply(base, S.plan(base, ops).edits).text;
  assert.ok(structured.startsWith('## Heading\n\nFIRST WORDS OF THE DRAFT'));
  r.done('p1', ops);
  assert.equal(r.s.pills.p1.work[0].kind, 'chunk');
  assert.equal(r.s.pills.p1.work[0].base, structured + '\n\nthird words arrive meanwhile',
    'the pass applied over its untouched base, then the waiting chunk landed and took its base');
  clean(r, 'p1');
  assert.equal(r.s.pills.p1.text, structured + '\n\nTHIRD WORDS ARRIVE MEANWHILE', 'the chunk Refine applied, nothing dropped');
  assert.deepEqual(r.s.pills.p1.work.map(j => [j.kind, !!j.background]), [['structure', true]], 'a new drained chunk earns one new pass');
  r.done('p1', []);
  assert.deepEqual(r.s.pills.p1.work, [], 'no further pass until another chunk lands and drains');
  assert.equal(r.s.pills.p1.note, '');
});

test('background pass: Send waits for it to apply, a typed edit wins, and no opt-in or a Reply box means no pass', () => {
  const r = rig('Manager A', { backgroundStructure: mainOnly });
  r.act({ type: 'record' }); r.cut('a'); r.act({ type: 'heard', chunk: 1, text: 'words to send now' }); clean(r, 'p1');
  r.act({ type: 'send', pill: 'p1', to: 'Manager A' });
  assert.deepEqual(r.s.pills.p1.work.map(j => j.kind), ['structure', 'send']);
  assert.equal(r.s.pills.p1.phase, 'waiting');
  r.done('p1', heading('WORDS TO SEND NOW'));
  assert.equal(r.s.pills.p1.work[0].stage, 'sending', 'the Send starts only after the pass applied');
  assert.ok(r.s.pills.p1.text.startsWith('## Heading'));

  const typed = rig('Manager A', { backgroundStructure: mainOnly });
  typed.act({ type: 'record' }); typed.cut('a'); typed.act({ type: 'heard', chunk: 1, text: 'words he edits' }); clean(typed, 'p1');
  typed.type('p1', 'WORDS HE EDITS by hand');
  typed.done('p1', heading('WORDS HE EDITS'));
  assert.equal(typed.s.pills.p1.text, 'WORDS HE EDITS by hand', 'the existing equality rule keeps his edit');
  assert.deepEqual(typed.s.pills.p1.work, [], 'a dropped pass does not run again by itself');

  for (const option of [null, mainOnly]) {
    const plain = rig('Manager A', { backgroundStructure: option }), box = option ? 'reply-1' : 'main';
    if (option) write(plain, box);
    plain.act({ type: 'record' });
    const id = plain.s.shown[box];
    plain.cut('a'); plain.act({ type: 'heard', chunk: 1, text: 'no pass here' }); clean(plain, id);
    assert.deepEqual(plain.s.pills[id].work, [], (option ? 'a Reply box' : 'the main box without opt-in') + ' keeps today\'s behaviour');
  }
});

test('real structure rejects a word-changing format but accepts the engine fix operation', () => {
  const r = rig(), text = 'one two three four';
  r.type('p1', text); r.act({ type: 'record' }); r.act({ type: 'finish' });
  r.done('p1', [{ op: 'format', find: text, replace: 'different words here instead' }]);
  assert.equal(r.s.pills.p1.text, text);
  r.act({ type: 'record' }); r.act({ type: 'finish' });
  r.done('p1', [{ op: 'fix', find: text, replace: 'different words here instead' }]);
  assert.equal(r.s.pills.p1.text, 'different words here instead');
});

test('named gap: edits during Refine or structure keep the words and drop the result', () => {
  const r = rig(); r.type('p1', 'one two three four');
  r.act({ type: 'refine', pill: 'p1' }); r.type('p1', 'typed while refining');
  r.done('p1', 'A provider result.'); assert.equal(r.s.pills.p1.text, 'typed while refining');
  r.act({ type: 'record' }); r.act({ type: 'finish' });
  r.type('p1', 'typed while structuring');
  r.done('p1', [{ op: 'fix', find: 'typed while refining', replace: 'lost words' }]);
  assert.equal(r.s.pills.p1.text, 'typed while structuring');
  assert.equal(r.s.pills.p1.undo, null);
});

test('R6/R7: Send keeps the tap destination through selection, failure, reload and retry', () => {
  const r = rig({ title: 'Manager A', executionId: 'manager-a', generation: 1 });
  r.type('p1', 'important');
  r.act({ type: 'send', pill: 'p1' }); const id = r.s.pills.p1.sendId, to = r.s.pills.p1.to;
  r.act({ type: 'select', manager: { title: 'Manager B', executionId: 'manager-b' } });
  r.act({ type: 'jobFailed', pill: 'p1', reason: 'May have arrived.' });
  assert.equal(r.s.pills.p1.text, 'important');
  assert.equal(r.s.pills.p1.sendId, id);
  r.act({ type: 'reload' }); r.act({ type: 'send', pill: 'p1' });
  assert.equal(r.s.pills.p1.sendId, id); assert.deepEqual(r.s.pills.p1.to, to);
  r.done('p1', { already: true }); assert.equal(r.s.pills.p1, undefined);
  assert.equal(r.s.recent[0].already, true);
});

test('R7: changing failed words retires their send id; an unchanged input does not', () => {
  const r = rig(); r.type('p1', 'first'); r.act({ type: 'send', pill: 'p1' });
  const id = r.s.pills.p1.sendId; r.act({ type: 'jobFailed', pill: 'p1' });
  r.type('p1', 'first'); assert.equal(r.s.pills.p1.sendId, id);
  r.type('p1', 'changed'); assert.equal(r.s.pills.p1.sendId, null);
  assert.equal(r.s.pills.p1.phase, 'writing');
  r.act({ type: 'select', manager: 'Manager B' }); r.act({ type: 'send', pill: 'p1' });
  assert.notEqual(r.s.pills.p1.sendId, id); assert.equal(r.s.pills.p1.to, 'Manager B');
});

test('R8: a sending snapshot reloads Failed, keeps words/id and starts no work', () => {
  const r = rig(); r.type('p1', 'words'); r.act({ type: 'send', pill: 'p1' });
  const snap = C.snapshot(r.s), saved = JSON.stringify(snap);
  const loaded = C.fromSnapshot(snap);
  assert.equal(JSON.stringify(snap), saved);
  assert.equal(loaded.pills.p1.phase, 'failed'); assert.match(loaded.pills.p1.note, /may have arrived/i);
  assert.equal(loaded.pills.p1.text, 'words'); assert.equal(loaded.pills.p1.sendId, r.s.pills.p1.sendId);
  assert.equal(loaded.sendingNow, null); assert.deepEqual(loaded.pills.p1.work, []);
  assert.equal(loaded.recorder.mode, 'off'); assert.deepEqual(loaded.chunks, {});
});

test('R8: snapshots are detached and retain all boxes, Undo, the bin and shown pills', () => {
  const r = rig(); r.type('p1', 'main'); write(r, 'note:a', 'note');
  const id = r.s.shown['note:a']; r.type(id, 'note words');
  r.act({ type: 'refine', pill: id }); r.done(id, 'Note words.');
  r.act({ type: 'delete', pill: id, confirmed: true });
  const snap = C.snapshot(r.s), loaded = C.fromSnapshot(snap);
  snap.pills.find(p => p.id === 'p1').text = 'outside write';
  assert.equal(r.s.pills.p1.text, 'main'); assert.equal(loaded.pills.p1.text, 'main');
  assert.equal(loaded.pills[id].undo, 'note words'); assert.equal(loaded.bin, id);
  assert.deepEqual(loaded.stack, ['main']);
});

test('R8: another tab owns the words until the one take-back event', () => {
  const r = rig(); r.type('p1', 'kept'); r.act({ type: 'otherTab' });
  for (const e of [{ type: 'type', pill: 'p1', text: 'lost' }, { type: 'record' }, { type: 'delete', pill: 'p1', confirmed: true }]) {
    assert.match(r.event(e).refused, /another tab/);
  }
  assert.equal(r.s.pills.p1.text, 'kept');
  r.act({ type: 'takeBack' }); r.type('p1', 'ours again'); assert.equal(r.s.pills.p1.text, 'ours again');
});

test('ownership transfer stops the recorder in the core as well as in the hardware shell', () => {
  const r = rig(); r.act({ type: 'record' }); r.act({ type: 'say', audio: true });
  r.act({ type: 'otherTab' });
  assert.equal(r.s.recorder.mode, 'off'); assert.equal(r.s.recorder.audio, false);
  assert.equal(r.s.recorder.heard, ''); assert.equal(r.s.owner, false);
  r.act({ type: 'takeBack' }); assert.equal(r.s.recorder.mode, 'off', 'taking ownership never restarts a recording');
});

test('R9/R10: the bin has no expiry and a second delete alone releases its old chunk', () => {
  const r = rig(); r.act({ type: 'record' }); r.cut('first words');
  const ask = r.event({ type: 'delete', pill: 'p1' });
  assert.match(ask.ask, /more on the way/); assert.equal(r.s.bin, null);
  r.act({ type: 'delete', pill: 'p1', confirmed: true });
  r.act({ type: 'heard', chunk: 1, text: 'first words' }); clean(r, 'p1');
  assert.equal(r.s.pills.p1.text, 'FIRST WORDS');
  const loaded = C.fromSnapshot(C.snapshot(r.s));
  assert.equal(loaded.bin, 'p1'); assert.equal(loaded.pills.p1.text, 'FIRST WORDS');
  r.type('p2', 'second'); r.act({ type: 'delete', pill: 'p2', confirmed: true });
  assert.equal(r.s.bin, 'p2'); assert.equal(r.s.pills.p1, undefined);
  assert.equal(r.act({ type: 'restore' }).ask, null); assert.equal(r.s.shown.main, 'p2');
});

test('R10: an empty pill deletes without asking; buffered audio asks once', () => {
  const r = rig(); assert.equal(r.act({ type: 'delete', pill: 'p1' }).ask, null);
  r.act({ type: 'record' }); r.act({ type: 'say', audio: true });
  const id = r.s.shown.main;
  assert.match(r.event({ type: 'delete', pill: id }).ask, /Delete/);
  assert.equal(r.act({ type: 'delete', pill: id, confirmed: true }).ask, null);
  assert.equal(r.s.bin, id); assert.equal(r.s.chunks[1].pill, id);
});

test('R11/R12: leaving an empty pill sweeps it; open boxes always show a pill', () => {
  const r = rig(); r.type('p1', 'kept'); r.act({ type: 'plus', box: 'main' });
  r.act({ type: 'tapPill', pill: 'p1' }); assert.equal(r.s.pills.p2, undefined);
  write(r, 'note:a', 'note'); const id = r.s.shown['note:a'];
  assert.ok(r.s.order['note:a'].includes(id)); r.act({ type: 'closeBox', box: 'note:a' });
  assert.equal(r.s.pills[id], undefined);
  write(r, 'note:a', 'note'); assert.ok(r.s.pills[r.s.shown['note:a']]);
});

test('chunk failure holds later work; Retry and Discard use the same ordered head', () => {
  const r = rig(); r.act({ type: 'record' }); r.cut('one'); r.cut('two');
  r.act({ type: 'heardFailed', chunk: 1 }); r.act({ type: 'heard', chunk: 2, text: 'two' });
  assert.equal(r.s.pills.p1.text, '');
  assert.match(C.status(r.s, 'p1'), /rest waits/);
  r.act({ type: 'retryChunk', chunk: 1 }); assert.equal(r.effects[0].chunk, 1);
  r.act({ type: 'heardFailed', chunk: 1 }); r.act({ type: 'discardChunk', chunk: 1 });
  assert.equal(r.s.pills.p1.text, 'two'); clean(r, 'p1');
  assert.equal(r.s.pills.p1.text, 'TWO');
});

test('Cancel send removes only the requested continuation; chunks still land', () => {
  const r = rig(); r.act({ type: 'record' }); r.cut('one');
  r.act({ type: 'send', pill: 'p1' }); r.act({ type: 'cancelSend', pill: 'p1' });
  assert.equal(r.s.pills.p1.phase, 'writing'); assert.equal(r.s.pills.p1.work.length, 1);
  r.act({ type: 'heard', chunk: 1, text: 'one' }); clean(r, 'p1');
  assert.equal(r.s.pills.p1.text, 'ONE'); assert.equal(r.s.sendingNow, null);
});

test('single-text Send closes immediately, but acknowledgement alone removes the words', () => {
  const r = rig(); write(r, 'note:a', 'note');
  const id = r.s.shown['note:a']; r.type(id, 'saved note');
  r.act({ type: 'send', pill: id }); assert.equal(C.front(r.s), 'main');
  assert.equal(r.s.pills[id].text, 'saved note');
  r.act({ type: 'jobFailed', pill: id, reason: 'unknown' }); assert.equal(r.s.pills[id].text, 'saved note');
  write(r, 'note:a', 'note'); r.act({ type: 'send', pill: id }); r.done(id, {});
  assert.equal(r.s.pills[id], undefined);
});

test('a background single-text Send does not refuse a new edit in the same box', () => {
  const r = rig(); write(r, 'boom:a', 'boom'); const first = r.s.shown['boom:a'];
  r.type(first, 'first answer'); r.act({ type: 'send', pill: first }); write(r, 'boom:a', 'boom');
  const next = r.s.shown['boom:a']; assert.notEqual(next, first);
  r.type(next, 'second answer'); assert.equal(r.s.pills[first].text, 'first answer');
  assert.equal(r.s.pills[next].text, 'second answer');
});

test('Reply Send waits for every contributing pill without moving a running callback', () => {
  const r = rig(); write(r, 'reply:a'); r.type('p2', 'instruction');
  r.act({ type: 'write', pill: 'p2' }); r.done('p2', ['block one', 'block two']);
  r.act({ type: 'tapPill', pill: 'p4' }); r.act({ type: 'record' }); r.cut('more');
  r.act({ type: 'heard', chunk: 1, text: 'more' });
  const jobId = r.s.pills.p4.work[0].id;
  r.act({ type: 'send', pill: 'p3' });
  assert.equal(r.s.pills.p4.work[0].id, jobId);
  assert.equal(r.s.sendingNow, null);
  clean(r, 'p4');
  assert.equal(r.s.sendingNow, 'p3');
  assert.equal(r.s.pills.p3.text, 'block one\n\n---\n\nblock two\n\nMORE');
  assert.equal(r.s.pills.p2.text, 'instruction', 'the instruction stays until the Send acknowledgement');
  r.done('p3', {}); assert.equal(r.s.pills.p2, undefined);
});

test('Reply Cancel send leaves each unjoined pill and its running work intact', () => {
  const r = rig(); write(r, 'reply:a'); r.type('p2', 'instruction');
  r.act({ type: 'write', pill: 'p2' }); r.done('p2', ['block one', 'block two']);
  r.act({ type: 'refine', pill: 'p4' }); r.act({ type: 'send', pill: 'p3' });
  r.act({ type: 'cancelSend', pill: 'p3' }); assert.equal(r.s.pills.p4.phase, 'writing');
  r.done('p4', 'Block two.'); assert.equal(r.s.pills.p4.text, 'Block two.');
  assert.equal(r.s.pills.p3.text, 'block one'); assert.equal(r.s.sendingNow, null);
});

test('manual structure uses the same ordered list and its captured Send waits for the result', () => {
  const r = rig('Manager A'); r.type('p1', 'one two three four');
  r.act({ type: 'refine', pill: 'p1' });
  const refineId = r.s.pills.p1.work[0].id;
  r.act({ type: 'structure', pill: 'p1', send: true, to: 'Manager A' });
  r.act({ type: 'select', manager: 'Manager B' });
  assert.deepEqual(r.s.pills.p1.work.map(j => j.kind), ['refine', 'structure', 'send']);
  assert.equal(r.s.pills.p1.work[0].id, refineId);
  r.done('p1', 'One two three four.');
  assert.equal(r.s.pills.p1.work[0].kind, 'structure');
  assert.equal(r.s.sendingNow, null);
  r.done('p1', [{ op: 'format', find: 'One two three four.', replace: '**One two three four.**' }]);
  assert.equal(r.s.pills.p1.text, '**One two three four.**');
  assert.equal(r.s.pills.p1.to, 'Manager A');
  assert.equal(r.s.pills.p1.phase, 'sending');
  assert.equal(r.s.pills.p1.undo, 'One two three four.');
});

test('manual structure without Send is explicit, undoable and never opens a delivery', () => {
  const r = rig(); r.type('p1', 'one two three four');
  r.act({ type: 'structure', pill: 'p1' });
  assert.equal(r.effects.filter(e => e.job === 'structure').length, 1);
  r.done('p1', [{ op: 'format', find: 'one two three four', replace: '**one two three four**' }]);
  assert.equal(r.s.pills.p1.text, '**one two three four**');
  assert.equal(r.s.sendingNow, null);
  assert.deepEqual(r.s.pills.p1.work, []);
  r.act({ type: 'undo', pill: 'p1' }); assert.equal(r.s.pills.p1.text, 'one two three four');
});

test('Refine Cancel aborts its exact slot, keeps words and removes the queued Send', () => {
  const r = rig(); r.type('p1', 'rough words');
  r.act({ type: 'send', pill: 'p1', refineFirst: true });
  const jobId = r.s.pills.p1.work[0].id;
  r.act({ type: 'cancelRefine', pill: 'p1' });
  assert.deepEqual(r.effects.filter(e => e.do === 'abort'), [{ do: 'abort', jobId }]);
  assert.equal(r.s.pills.p1.text, 'rough words');
  assert.equal(r.s.pills.p1.phase, 'writing');
  assert.equal(r.s.pills.p1.sendId, null);
  assert.equal(r.s.sendingNow, null);
  assert.deepEqual(r.s.pills.p1.work, []);
  assert.match(r.event({ type: 'jobDone', pill: 'p1', jobId, result: 'late replacement' }).refused, /no longer/);
  assert.equal(r.s.pills.p1.text, 'rough words');
});

test('Refine Cancel on a multi-pill Reply RA&S releases joined parts and aborts their continuation Refines', () => {
  const r = rig();
  r.act({ type: 'openBox', box: 'reply:turn1', kind: 'reply', title: 'Reply', to: 'mgr' });
  const instr = r.s.shown['reply:turn1'];
  r.act({ type: 'write', pill: instr, mode: 'short' });
  r.done(instr, [{ text: '', meta: { summary: '### One', ticked: true, chosen: true } }, { text: '', meta: { summary: '### Two', ticked: true, chosen: true } }]);
  const blocks = r.s.order['reply:turn1'].filter(id => r.s.pills[id].role === 'block');
  r.type(blocks[0], 'first rough');
  r.type(blocks[1], 'second rough');
  r.act({ type: 'refine', pill: blocks[0], continuation: true });
  r.act({ type: 'refine', pill: blocks[1], continuation: true });
  r.act({ type: 'send', pill: blocks[0], to: 'mgr' });
  assert.equal(r.s.pills[blocks[0]].phase, 'waiting');
  assert.equal(r.s.pills[blocks[1]].phase, 'waiting');
  const job0 = r.s.pills[blocks[0]].work[0].id;
  const job1 = r.s.pills[blocks[1]].work[0].id;
  r.act({ type: 'cancelRefine', pill: blocks[0] });
  const aborted = r.effects.filter(e => e.do === 'abort').map(e => e.jobId);
  assert.ok(aborted.includes(job0), 'primary pill Refine aborted');
  assert.ok(aborted.includes(job1), 'joined sibling continuation Refine aborted');
  assert.equal(r.s.pills[blocks[0]].phase, 'writing');
  assert.equal(r.s.pills[blocks[1]].phase, 'writing');
  assert.deepEqual(r.s.pills[blocks[0]].work, []);
  assert.deepEqual(r.s.pills[blocks[1]].work, []);
});

test('a failed manual Refine stops RA&S without sending or losing its words', () => {
  const r = rig(); r.type('p1', 'rough words');
  r.act({ type: 'send', pill: 'p1', refineFirst: true });
  r.act({ type: 'jobFailed', pill: 'p1', reason: 'provider unavailable' });
  assert.equal(r.s.pills.p1.text, 'rough words');
  assert.equal(r.s.pills.p1.phase, 'writing');
  assert.deepEqual(r.s.pills.p1.work, []);
  assert.equal(r.s.sendingNow, null);
  assert.match(C.status(r.s, 'p1'), /provider unavailable/);
});

for (const outcome of ['failed', 'unapplied']) for (const timing of ['before Finish', 'after Finish queued']) test((outcome === 'failed' ? 'a failed' : 'an unapplied') + ' chunk cleanup ' + timing + ' downgrades to Finish; a later explicit Send remains usable', () => {
  const r = rig(); r.act({type:'record'}); r.cut('raw chunk words');
  r.act({type:'heard', chunk:1, text:'raw chunk words'});
  if (outcome === 'unapplied') r.type('p1', 'raw chunk words and a later edit');
  const kept = r.s.pills.p1.text;
  if (timing === 'after Finish queued') {
    r.act({type:'finish', send:true});
    assert.ok(r.s.pills.p1.work.some(j => j.kind === 'send'));
  } else r.act({type:'pause'});
  if (outcome === 'failed') r.act({type:'jobFailed', pill:'p1', reason:'cleanup refused'});
  else r.done('p1', 'a result that cannot replace the edited passage');
  if (timing === 'before Finish') r.act({type:'finish', send:true});
  assert.equal(r.s.pills.p1.text, kept);
  assert.equal(r.s.sendingNow, null);
  assert.ok(!r.s.pills.p1.work.some(j => j.kind === 'send'));
  assert.equal(r.s.pills.p1.work[0].kind, 'structure', 'the plain Finish pass still completes');
  r.done('p1', []);
  assert.match(C.status(r.s, 'p1'), /nothing was sent/);
  assert.equal(r.s.pills.p1.text, kept);
  assert.equal(r.s.pills.p1.phase, 'writing');
  assert.equal(r.s.sendingNow, null);
  r.act({type:'send', pill:'p1'});
  assert.equal(r.s.sendingNow, 'p1');
  assert.equal(r.s.pills.p1.text, kept);
});

test('a refused contributing Reply chunk stops its joined Send, not an unrelated Send already on its way', () => {
  const r = rig(); r.type('p1', 'an unrelated message'); r.act({type:'send', pill:'p1'});
  write(r, 'reply:a'); const instruction = r.s.shown['reply:a'];
  r.type(instruction, 'instruction'); r.act({type:'write', pill:instruction}); r.done(instruction, ['block one', 'block two']);
  const [first, second] = r.s.order['reply:a'].filter(id => r.s.pills[id].role === 'block');
  r.act({type:'tapPill', pill:second}); r.act({type:'record'}); r.cut('raw reply words');
  r.act({type:'heard', chunk:1, text:'raw reply words'});
  r.act({type:'send', pill:first});
  r.act({type:'jobFailed', pill:second, reason:'cleanup refused'});
  assert.equal(r.s.sendingNow, 'p1');
  assert.equal(r.s.pills[first].text, 'block one');
  assert.equal(r.s.pills[second].text, 'block two\n\nraw reply words');
  assert.equal(r.s.pills[first].phase, 'writing');
  assert.equal(r.s.pills[second].phase, 'writing');
  assert.ok(!r.s.pills[first].work.some(j => j.kind === 'send'));
  r.done('p1', {acknowledged:true});
  assert.equal(r.s.sendingNow, null, 'settling the unrelated Send cannot restart the refused continuation');
});

test('Start keeps the existing empty-paragraph launch usable, unlike an empty chat Send', () => {
  const r = rig(); write(r, 'new', 'new');
  const pill = r.s.shown.new;
  r.act({ type: 'send', pill, to: { name: 'Manager-Session-500' } });
  assert.equal(r.s.pills[pill].phase, 'sending');
  assert.equal(r.s.pills[pill].text, '');
  assert.ok(r.s.pills[pill].sendId);
  r.done(pill, { acknowledged: true });
  assert.equal(r.s.pills[pill], undefined);
  assert.match(r.event({ type: 'send', pill: r.s.shown.main }).refused, /nothing to send/i);
});

test('a real Reply or launch handoff preserves the front pill and uses the same Send slot', () => {
  const r = rig(); r.type('p1', 'Dan is still dictating here.');
  r.act({ type: 'receive', text: 'Submitted opening.', to: 'New Manager', sendId: 'retained-opening-id', send: true });
  assert.equal(r.s.shown.main, 'p1');
  assert.equal(r.s.pills.p1.text, 'Dan is still dictating here.');
  assert.equal(r.s.pills.p2.sendId, 'retained-opening-id');
  assert.equal(r.s.pills.p2.to, 'New Manager');
  assert.equal(r.s.sendingNow, 'p2');
  r.act({ type: 'receive', text: 'Reply sections.', to: 'Reply Manager', send: true });
  assert.equal(r.s.pills.p3.phase, 'waiting');
  r.done('p2', { acknowledged: true });
  assert.equal(r.s.sendingNow, 'p3');
});

test('R11: a hidden empty pill disappears when its silent cut finishes', () => {
  const r = rig(); r.type('p1', 'keep this pill');
  r.act({ type: 'record' }); r.act({ type: 'plus', box: 'main' });
  const blank = r.s.shown.main;
  r.act({ type: 'say', audio: true }); r.act({ type: 'tapPill', pill: 'p1' });
  assert.equal(r.s.chunks[1].pill, blank);
  assert.ok(r.s.pills[blank], 'the packet still has its stamped pill');
  r.act({ type: 'heard', chunk: 1, text: '' });
  assert.equal(r.s.pills[blank], undefined);
  assert.deepEqual(r.s.order.main, ['p1']);
});
